/*
 * execviz 3D renderer (three.js, global THREE from vendor/three.bundle.min.js).
 * Glass blocks on a dark circuit board, glowing routes and messages, bloom.
 * The same frames as the 2D renderer drive it (engine.frameAt).
 */
(function (root) {
  'use strict';
  const T = root.THREE;

  // a change: the other run's part is dimmed, its outlines, ring and label keep their colour at these opacities
  const GHOST_EDGE = 0.7, GHOST_RING = 0.6, GHOST_LABEL = 0.75;
  // links by kind: saturated, readable on the dark, violet and emerald backgrounds
  const LINK_COL = { waits: 0xffa33a, holds: 0x3ee0ff, depends: 0xffd83a, replicates: 0x6f8cff, member: 0x8fd0ff, subscribes: 0x3ee8b0, refers: 0x5cb0ff };
  const TONE = { neutral: 0x3a8fd0, ok: 0x52d9ff, good: 0x3ee88a, progress: 0xffd83a, warn: 0xffa33a, bad: 0xff3048, added: 0xb46cff, added2: 0x2fd6a0, removed: 0x7a8794 };
  // nested actors: a thread stands taller and narrower than a component's cube, a service is a wider crystal
  const ACTOR_NESTED = { thread: [0.72, 1.0, 0.72], service: [0.95, 0.95, 0.95], timer: [0.85, 0.8, 0.85], clock: [0.85, 0.8, 0.85] };
  const ACTOR_SIZE = { node: [1.35, 1.35, 1.35], service: [1.7, 0.9, 1.5], client: [1.0, 1.0, 1.0], harness: [1.0, 1.0, 1.0], clock: [1.0, 0.5, 1.0] };
  const SYMBOL = {
    node: '▣', client: '◉', service: '◈', component: '⚙', thread: '≋', timer: '⏱', clock: '◷', harness: '⚑',
    transaction: 'T', lock: 'L', record: 'R', replica: 'P', log: '≡', snapshot: 'S', future: '◌',
    state: '◆', config: 'C', storage: 'D', counter: '#', value: '=', error: '!'
  };

  // --- procedural textures -------------------------------------------------
  function rng(seed) { let s = seed >>> 0 || 1; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

  let MAX_ANISO = 8;
  const GLASS_OPACITY = 1; // the glass is a refracting (transmission) shell: opacity only fades it in/out

  // PCB face for the inner chip cube: dark navy board, bright cyan traces with 45° bends and a soft
  // glow drawn into the texture itself (so it stays sharp and does not depend on bloom), vias,
  // and a concentric "die" in the middle. Same face on all six sides.
  // the circuit's colours: the common blue; violet (only in alternative 1), emerald (alternative 2), grey (only in the
  // baseline): the element itself changes colour instead of a ring under it
  const PCB = {
    base: { line: '#7ff0ff', h1: '30,150,255', h2: '70,200,255', r1: '40,170,255', r2: '80,210,255', g0: '160,240,255', g1: '40,160,255', edge: '90,200,255', grid: '40,110,170', core: '#e8fdff', bg0: '#061630', bg1: '#020812', dot: '#04122a' },
    added: { line: '#e0b8ff', h1: '150,70,255', h2: '190,120,255', r1: '160,80,255', r2: '200,140,255', g0: '235,200,255', g1: '150,70,255', edge: '190,130,255', grid: '110,60,170', core: '#f6eaff', bg0: '#1a0b33', bg1: '#08030f', dot: '#16082a' },
    added2: { line: '#9effd8', h1: '30,200,150', h2: '70,230,180', r1: '40,210,160', r2: '90,240,190', g0: '170,255,225', g1: '30,200,150', edge: '80,220,170', grid: '30,130,100', core: '#e8fff6', bg0: '#04241c', bg1: '#010d09', dot: '#03201a' },
    removed: { line: '#c4ccd4', h1: '110,120,130', h2: '150,160,170', r1: '120,130,140', r2: '160,170,180', g0: '220,225,230', g1: '110,120,130', edge: '150,160,170', grid: '80,88,96', core: '#f0f2f4', bg0: '#161a1f', bg1: '#07090b', dot: '#12161a' }
  };
  function circuitTexture(seed, size = 1024, color = '#7ff0ff', density = 1, tag = 'base') {
    const p = PCB[tag] || PCB.base;
    if (tag !== 'base') color = p.line;
    const c = document.createElement('canvas'); c.width = c.height = size;
    const g = c.getContext('2d');
    const k = size / 512; // thin crisp traces; the glow halo keeps them visible when the cube is small
    const bg = g.createRadialGradient(size / 2, size / 2, size * 0.1, size / 2, size / 2, size * 0.75);
    bg.addColorStop(0, p.bg0); bg.addColorStop(1, p.bg1);
    g.fillStyle = bg; g.fillRect(0, 0, size, size);
    const r = rng(seed);
    const grid = 34, cell = size / grid;
    const P = (i) => (i + 0.5) * cell;
    // faint substrate grid
    g.strokeStyle = `rgba(${p.grid}, .16)`; g.lineWidth = 1;
    g.beginPath();
    for (let i = 0; i < grid; i += 2) { g.moveTo(P(i), 0); g.lineTo(P(i), size); g.moveTo(0, P(i)); g.lineTo(size, P(i)); }
    g.stroke();

    const used = new Set();
    const key = (x, y) => x + ',' + y;
    // path of grid points with straight runs and 45° jogs
    function route(x, y, dx, dy, steps) {
      const pts = [[x, y]];
      for (let s2 = 0; s2 < steps; s2++) {
        const run = 2 + Math.floor(r() * 5);
        for (let i = 0; i < run; i++) {
          const nx = x + dx, ny = y + dy;
          if (nx < 1 || ny < 1 || nx > grid - 2 || ny > grid - 2 || used.has(key(nx, ny))) return pts;
          x = nx; y = ny; used.add(key(x, y)); pts.push([x, y]);
        }
        // 45° jog then continue straight in the original direction
        const side = r() < 0.5 ? 1 : -1;
        const jx = dx === 0 ? side : dx, jy = dy === 0 ? side : dy;
        const jog = 1 + Math.floor(r() * 3);
        for (let i = 0; i < jog; i++) {
          const nx = x + jx, ny = y + jy;
          if (nx < 1 || ny < 1 || nx > grid - 2 || ny > grid - 2 || used.has(key(nx, ny))) return pts;
          x = nx; y = ny; used.add(key(x, y)); pts.push([x, y]);
        }
      }
      return pts;
    }
    function stroke(pts, w) {
      if (pts.length < 2) return;
      const path = () => { g.beginPath(); g.moveTo(P(pts[0][0]), P(pts[0][1])); for (const [x, y] of pts.slice(1)) g.lineTo(P(x), P(y)); };
      g.lineJoin = 'round'; g.lineCap = 'round';
      path(); g.strokeStyle = `rgba(${p.h1}, .18)`; g.lineWidth = w * 6 * k; g.stroke();
      path(); g.strokeStyle = `rgba(${p.h2}, .5)`; g.lineWidth = w * 2.6 * k; g.stroke();
      path(); g.strokeStyle = color; g.lineWidth = w * k; g.stroke();
      const [ex, ey] = pts[pts.length - 1];
      g.fillStyle = color; g.beginPath(); g.arc(P(ex), P(ey), 3.6 * k, 0, Math.PI * 2); g.fill();
      g.fillStyle = p.dot; g.beginPath(); g.arc(P(ex), P(ey), 1.6 * k, 0, Math.PI * 2); g.fill();
    }

    // die: concentric squares with breaks
    const lo = Math.floor(grid * 0.36), hi = Math.ceil(grid * 0.64) - 1;
    for (let x = lo - 1; x <= hi + 1; x++) for (let y = lo - 1; y <= hi + 1; y++) used.add(key(x, y));
    const cx = size / 2;
    for (let ring = 0; ring < 4; ring++) {
      const half = (hi - lo + 1) * cell / 2 - ring * cell * 0.9;
      if (half < cell * 0.8) break;
      const gap = r() * 4 | 0;
      const pts = [[cx - half, cx - half], [cx + half, cx - half], [cx + half, cx + half], [cx - half, cx + half]];
      for (let e = 0; e < 4; e++) {
        if (e === gap && ring > 0) continue;
        const [a, b] = [pts[e], pts[(e + 1) % 4]];
        for (const [w, st] of [[ring ? 7 : 10, `rgba(${p.r1},.22)`], [ring ? 3.5 : 5, `rgba(${p.r2},.45)`], [ring ? 1.6 : 2.6, color]]) {
          g.strokeStyle = st; g.lineWidth = w * k; g.lineCap = 'square';
          g.beginPath(); g.moveTo(a[0], a[1]); g.lineTo(b[0], b[1]); g.stroke();
        }
      }
    }
    g.fillStyle = color; g.globalAlpha = 0.9;
    const glow = g.createRadialGradient(cx, cx, 0, cx, cx, cell * 3.2);
    glow.addColorStop(0, `rgba(${p.g0}, .9)`); glow.addColorStop(1, `rgba(${p.g1}, 0)`);
    g.globalAlpha = 1; g.fillStyle = glow; g.fillRect(cx - cell * 3.2, cx - cell * 3.2, cell * 6.4, cell * 6.4);
    g.fillStyle = p.core; g.fillRect(cx - cell * 0.8, cx - cell * 0.8, cell * 1.6, cell * 1.6);
    g.globalAlpha = 1;

    // traces out of the die on every side
    for (let i = lo; i <= hi; i += 2) {
      if (r() < 0.85) stroke(route(i, lo - 1, 0, -1, 3), r() < 0.3 ? 2.6 : 1.7);
      if (r() < 0.85) stroke(route(i, hi + 1, 0, 1, 3), r() < 0.3 ? 2.6 : 1.7);
      if (r() < 0.85) stroke(route(lo - 1, i, -1, 0, 3), r() < 0.3 ? 2.6 : 1.7);
      if (r() < 0.85) stroke(route(hi + 1, i, 1, 0, 3), r() < 0.3 ? 2.6 : 1.7);
    }
    // loose traces in the free space
    for (let i = 0; i < 60 * density; i++) {
      const x = 1 + Math.floor(r() * (grid - 2)), y = 1 + Math.floor(r() * (grid - 2));
      if (used.has(key(x, y))) continue;
      used.add(key(x, y));
      const dir = [[1, 0], [-1, 0], [0, 1], [0, -1]][Math.floor(r() * 4)];
      stroke(route(x, y, dir[0], dir[1], 2), 1.4);
    }
    // board edge
    g.strokeStyle = `rgba(${p.edge}, .55)`; g.lineWidth = 3 * k; g.strokeRect(4 * k, 4 * k, size - 8 * k, size - 8 * k);
    const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace; t.anisotropy = MAX_ANISO;
    t.minFilter = T.LinearMipmapLinearFilter; t.magFilter = T.LinearFilter; t.generateMipmaps = true;
    return t;
  }

  // Scene base: a plain dark navy board with a soft diagonal gradient, no traces (they only added noise)
  function baseTexture() {
    const c = document.createElement('canvas'); c.width = c.height = 256;
    const g = c.getContext('2d');
    const bg = g.createLinearGradient(0, 0, 256, 256);
    bg.addColorStop(0, '#071830'); bg.addColorStop(1, '#040f20');
    g.fillStyle = bg; g.fillRect(0, 0, 256, 256);
    const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace;
    return t;
  }

  function symbolTexture(sym, color) {
    const c = document.createElement('canvas'); c.width = c.height = 128;
    const g = c.getContext('2d');
    g.fillStyle = 'rgba(0,0,0,0)'; g.fillRect(0, 0, 128, 128);
    g.strokeStyle = color; g.lineWidth = 5; g.globalAlpha = 0.9;
    g.strokeRect(10, 10, 108, 108);
    g.font = 'bold 64px ui-monospace, Menlo, monospace'; g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillStyle = color; g.fillText(sym, 64, 68);
    const t = new T.CanvasTexture(c); t.colorSpace = T.SRGBColorSpace;
    return t;
  }

  // --- renderer --------------------------------------------------------------
  function create(container, overlay) {
    const renderer = new T.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(1.5, root.devicePixelRatio || 1));   // more costs the GPU much and shows little
    renderer.toneMapping = T.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 0.8;
    MAX_ANISO = renderer.capabilities.getMaxAnisotropy ? renderer.capabilities.getMaxAnisotropy() : 8;
    renderer.outputColorSpace = T.SRGBColorSpace;
    container.appendChild(renderer.domElement);

    const scene = new T.Scene();
    scene.background = new T.Color(0x05080c);
    scene.fog = new T.FogExp2(0x05080c, 0.012);
    const pmrem = new T.PMREMGenerator(renderer);
    // soft studio environment: a dim blue gradient dome with two broad soft panels and no small hot lamps,
    // so glass gets gentle reflections and nothing burns out white
    const envScene = new T.Scene();
    const dome = new T.Mesh(new T.SphereGeometry(50, 32, 16), new T.ShaderMaterial({
      side: T.BackSide, depthWrite: false,
      vertexShader: 'varying vec3 vP; void main(){ vP = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
      fragmentShader: 'varying vec3 vP; void main(){ float h = vP.y * 0.5 + 0.5; vec3 c = mix(vec3(0.01, 0.015, 0.03), vec3(0.18, 0.32, 0.5), smoothstep(0.35, 1.0, h)); gl_FragColor = vec4(c, 1.0); }'
    }));
    envScene.add(dome);
    for (const [x, y, z, w, hgt, k] of [[-18, 24, 14, 30, 18, 0.5], [20, 12, -16, 22, 12, 0.28]]) {
      const panel = new T.Mesh(new T.PlaneGeometry(w, hgt), new T.MeshBasicMaterial({ color: new T.Color(0.55 * k, 0.75 * k, 1.0 * k), side: T.DoubleSide }));
      panel.position.set(x, y, z); panel.lookAt(0, 0, 0); envScene.add(panel);
    }
    scene.environment = pmrem.fromScene(envScene, 0.06).texture;

    const camera = new T.PerspectiveCamera(32, 1, 0.1, 500);
    const controls = new T.OrbitControls(camera, renderer.domElement);
    controls.addEventListener('start', () => { userMoved = true; camAnim = null; });
    // the player draws a still scene only when something changes: the camera moved by hand is such a change
    let onChange = null;
    controls.addEventListener('change', () => { if (onChange) onChange(); });
    controls.enableDamping = false; // no inertia: the scene stops as soon as the mouse is released
    // left drag moves the scene, right drag turns it, the wheel zooms; touch: one finger moves, two turn and zoom
    // (OrbitControls keeps the context menu off the canvas)
    controls.mouseButtons = { LEFT: T.MOUSE.PAN, MIDDLE: T.MOUSE.DOLLY, RIGHT: T.MOUSE.ROTATE };
    controls.touches = { ONE: T.TOUCH.PAN, TWO: T.TOUCH.DOLLY_ROTATE };
    const CAM_MIN_Y = 0.06; // just above the board: the camera can look along it but never from underneath
    controls.maxPolarAngle = Math.PI / 2;

    scene.add(new T.AmbientLight(0x6a8cff, 0.12));
    scene.add(new T.HemisphereLight(0x9cc8ff, 0x060a14, 0.55)); // soft fill: glass and plinths read without hot spots
    const key = new T.DirectionalLight(0xbfe6ff, 0.45); key.position.set(-6, 14, 8); scene.add(key);
    const rim = new T.DirectionalLight(0x3aa0ff, 0.3); rim.position.set(10, 6, -10); scene.add(rim);

    const composer = new T.EffectComposer(renderer);
    composer.addPass(new T.RenderPass(scene, camera));
    const bloom = new T.UnrealBloomPass(new T.Vector2(512, 512), 0.28, 0.3, 0.85);
    composer.addPass(bloom);
    composer.addPass(new T.OutputPass());

    let world = null;     // per-model group
    let objs = {};        // id -> mesh bundle
    let labels = {};      // id -> div
    let routes = {};      // key -> route bundle
    let model = null, L = null, center = { x: 0, y: 0 };
    let time = 0;
    let userMoved = false;
    let camAnim = null;   // {pos, target, t0}: flying back to the automatic view

    const W = (x, y, h = 0) => new T.Vector3(x - center.x, h, y - center.y);

    const shared = {
      glass: new T.MeshPhysicalMaterial({ color: 0xdff2ff, metalness: 0, roughness: 0.1, transmission: 1, thickness: 0.3, ior: 1.4, attenuationColor: new T.Color(0x8cc8ff), attenuationDistance: 5, transparent: true, opacity: 1, envMapIntensity: 0.12, specularIntensity: 0.12, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 2 }),
      rim: new T.ShaderMaterial({
        uniforms: { color: { value: new T.Color(0x8fe4ff) }, opacity: { value: 1 } },
        vertexShader: 'varying vec3 vN; varying vec3 vV; void main(){ vec4 mv = modelViewMatrix * vec4(position, 1.0); vN = normalize(normalMatrix * normal); vV = normalize(-mv.xyz); gl_Position = projectionMatrix * mv; }',
        fragmentShader: 'uniform vec3 color; uniform float opacity; varying vec3 vN; varying vec3 vV; void main(){ float f = pow(1.0 - abs(dot(normalize(vN), normalize(vV))), 3.5); gl_FragColor = vec4(color * f * 0.3 * opacity, 1.0); }',
        transparent: true, depthWrite: false, blending: T.AdditiveBlending, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 2
      }),
      edge: new T.LineBasicMaterial({ color: 0xc8f4ff, transparent: true, opacity: 0.9, blending: T.AdditiveBlending, depthWrite: false })
    };

    function disposeWorld() {
      if (!world) return;
      for (const g of Object.values(objs)) if (g.userData.pcbAll) for (const x of Object.values(g.userData.pcbAll)) x.dispose();
      world.traverse((o) => { if (o.geometry) o.geometry.dispose(); for (const m of [].concat(o.material || [])) if (m !== shared.glass && m !== shared.edge && m !== shared.rim) { if (m.map) m.map.dispose(); m.dispose(); } });
      scene.remove(world);
      for (const d of Object.values(labels)) d.remove();
      objs = {}; labels = {}; routes = {};
    }

    function label(id, cls) {
      const d = document.createElement('div');
      d.className = 'lbl ' + (cls || '');
      overlay.appendChild(d);
      labels[id] = d;
      return d;
    }

    const RING_MIN_PX = 3;
    // The shape says the kind (the table and the n-gon specs are in engine.shapes, renderer-only): a thread a
    // hexagonal prism, a service an octahedron, a timer a pyramid, a client a triangular prism, node and component
    // boxes; flat things: a lock a truncated pyramid, a counter a hexagonal tile, a log an octagonal one, a future or
    // a state a truncated octagonal one. Edges and circuit lines keep their meaning on every shape.
    const SH = () => root.ExecViz.engine.shapes;
    const shapeOf = (kind, type) => SH().of(kind, type);
    // a solid of that shape filling a w x h x d box, centred at the origin
    function solid(shape, w, h, d) {
      const r = Math.min(w, d) / 2, s = SH().spec(shape);
      let g;
      if (shape === 'octa') { g = new T.OctahedronGeometry(1); g.scale(w / 2, h / 2, d / 2); }
      else if (!s || shape === 'box') g = new T.BoxGeometry(w, h, d);
      else { g = new T.CylinderGeometry(s.R * r * s.top, s.R * r, h, s.n); g.rotateY(s.rot); }
      return g;
    }
    // which material of a solid's groups is a side face (the box: its four sides; a prism: its mantle; else all)
    const sideSlots = (shape, side, none) => (shape === 'box' ? [side, side, none, none, side, side] : shape === 'octa' ? side : [side, none, none]);

    function makeBlock(id, type, kind, isTop) {
      const g = new T.Group();
      let size;
      if (kind === 'actor' && isTop) size = ACTOR_SIZE[type] || [1.2, 1.2, 1.2];
      else if (kind === 'actor') size = ACTOR_NESTED[type] || [0.8, 0.8, 0.8];
      else size = [0.9, 0.38, 0.9];
      const shape = shapeOf(kind, type);
      const geo = solid(shape, size[0], size[1], size[2]); // the glass hull: its edges are exactly the frame lines
      const glass = new T.Mesh(geo, shared.glass.clone());
      glass.position.y = size[1] / 2;
      glass.material.thickness = Math.min(size[0], size[1], size[2]) * 0.07; // a gentle, coherent offset: more turns the inner cube into odd clipped shapes strength follows the cube size
      // fresnel rim: the glass shows as a soft cyan sheen along its silhouette and edges
      const rim = new T.Mesh(geo, shared.rim.clone());
      rim.position.y = size[1] / 2; rim.renderOrder = 3;
      g.add(rim);
      g.userData.rim = rim;
      g.add(glass);
      const edges = new T.LineSegments(new T.EdgesGeometry(geo), shared.edge.clone());
      edges.renderOrder = 4; // exactly on the glass edges; the glass is pushed back with polygonOffset so it never hides them
      edges.position.y = size[1] / 2;
      g.add(edges);
      // inner core: circuit chip (actors) or glowing slab (objects)
      let core;
      if (kind === 'actor') {
        const tex = circuitTexture(hash(id), isTop ? 1024 : 512, '#7ff0ff', isTop ? 1.2 : 0.7);
        // the same board in another run's colours, made when first needed
        const texs = { base: tex };
        g.userData.pcb = (tag) => texs[tag] || (texs[tag] = circuitTexture(hash(id), isTop ? 1024 : 512, '#7ff0ff', isTop ? 1.2 : 0.7, tag));
        g.userData.pcbAll = texs;
        g.userData.pcbTag = 'base';
        const cm = new T.MeshStandardMaterial({ color: 0x0c1c33, map: tex, emissive: 0xffffff, emissiveMap: tex, emissiveIntensity: 1.25, roughness: 0.85, metalness: 0, envMapIntensity: 0.08, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 2 });
        const s = size.map((v) => v * 0.62);
        core = new T.Mesh(solid(shape, s[0], s[1], s[2]), cm);
        core.position.y = size[1] / 2;
        // crisp bright edges of the inner solid
        const ce = new T.LineSegments(new T.EdgesGeometry(solid(shape, s[0] * 1.004, s[1] * 1.004, s[2] * 1.004)), new T.LineBasicMaterial({ color: 0x9ff4ff }));
        ce.position.y = size[1] / 2;
        g.add(ce);
        g.userData.coreEdges = ce;
      } else {
        const cm = new T.MeshStandardMaterial({ color: 0x0a1a28, emissive: 0x3fb8ff, emissiveIntensity: 0.5, roughness: 0.6, envMapIntensity: 0.08 });
        core = new T.Mesh(solid(shape, size[0] * 0.66, size[1] * 0.4, size[2] * 0.66), cm);
        core.position.y = size[1] / 2;
        // the kind's square tile on the top face: as large as fits inside it, with a margin
        const tile = shape === 'box' ? size[0] * 0.6 : 2 * SH().square(SH().top(shape, Math.min(size[0], size[2]) / 2)) * 0.88;
        const sym = new T.Mesh(new T.PlaneGeometry(tile, tile), new T.MeshBasicMaterial({ map: symbolTexture(SYMBOL[type] || '?', '#7fc8e6'), transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
        sym.rotation.x = -Math.PI / 2; sym.position.y = size[1] + 0.012;
        g.add(sym);
        g.userData.sym = sym;
      }
      g.add(core);
      // floor glow ring for violations / flashes
      const ring = new T.Mesh(new T.RingGeometry(0.62, 0.72, 48), new T.MeshBasicMaterial({ color: TONE.bad, transparent: true, opacity: 0, side: T.DoubleSide, blending: T.AdditiveBlending, depthWrite: false }));
      ring.rotation.x = -Math.PI / 2; ring.position.y = 0.02;
      ring.scale.setScalar(Math.max(size[0], size[2]) * 1.1);
      g.add(ring);
      // the side faces, coloured only to mark a block that already shows its state (green / orange / red) as new
      // (violet) or removed (grey) in this run; top and bottom stay clear
      const sideMat = new T.MeshBasicMaterial({ color: TONE.added, transparent: true, opacity: 0, side: T.DoubleSide, blending: T.AdditiveBlending, depthWrite: false });
      const noFace = new T.MeshBasicMaterial({ visible: false });
      const sides = new T.Mesh(solid(shape, size[0] * 1.012, size[1] * 0.98, size[2] * 1.012), sideSlots(shape, sideMat, noFace));
      sides.position.y = size[1] / 2; sides.renderOrder = 2; sides.visible = false;
      g.add(sides);
      g.userData.sides = sides;
      // cross for crashed / lost
      const xg = new T.BufferGeometry().setFromPoints([new T.Vector3(-0.5, 0, -0.5), new T.Vector3(0.5, 0, 0.5), new T.Vector3(0.5, 0, -0.5), new T.Vector3(-0.5, 0, 0.5)]);
      const cross = new T.LineSegments(xg, new T.LineBasicMaterial({ color: TONE.bad, transparent: true, opacity: 0, blending: T.AdditiveBlending }));
      cross.scale.set(size[0] * 1.2, 1, size[2] * 1.2); cross.position.y = size[1] + 0.03;
      g.add(cross);
      // check mark for a success anchor
      const cg = new T.BufferGeometry().setFromPoints([new T.Vector3(-0.42, 0, 0.02), new T.Vector3(-0.12, 0, 0.36), new T.Vector3(-0.12, 0, 0.36), new T.Vector3(0.46, 0, -0.38)]);
      const check = new T.LineSegments(cg, new T.LineBasicMaterial({ color: TONE.good, transparent: true, opacity: 0, blending: T.AdditiveBlending }));
      check.scale.set(size[0] * 0.9, 1, size[2] * 0.9); check.position.y = size[1] + 0.03; check.visible = false;
      g.add(check);
      Object.assign(g.userData, { glass, edges, core, ring, cross, check, size, kind, type, isTop });
      // a nested block also gets a plain stand-in: one opaque box in the colour of its state, shown while the block is
      // small on screen; the glass, the chip and the symbol appear only when the camera comes close
      if (!isTop) {
        const sg = solid(shape, size[0] * 0.92, size[1] * 0.92, size[2] * 0.92);
        const simple = new T.Mesh(sg, new T.MeshStandardMaterial({ color: 0x3a8fd0, emissive: 0x3a8fd0, emissiveIntensity: 0.35, roughness: 0.7, metalness: 0, transparent: true }));
        simple.position.y = size[1] * 0.46;
        const se = new T.LineSegments(new T.EdgesGeometry(sg), new T.LineBasicMaterial({ color: 0x9fe6ff, transparent: true }));
        simple.add(se);
        simple.visible = false;
        g.add(simple);
        g.userData.simple = simple; g.userData.simpleEdges = se;
        g.userData.full = [glass, rim, edges, core, g.userData.coreEdges, g.userData.sym].filter(Boolean);
      }
      return g;
    }

    function hash(s) { let h = 2166136261; for (const ch of String(s)) h = Math.imul(h ^ ch.charCodeAt(0), 16777619); return h >>> 0; }

    function arcCurve(a, b, lift) {
      const mid = a.clone().add(b).multiplyScalar(0.5);
      const d = a.distanceTo(b);
      mid.y += lift == null ? Math.min(3.2, 0.5 + d * 0.28) : lift;
      return new T.QuadraticBezierCurve3(a, mid, b);
    }

    // the run's colours: its messages and its tint ({keep: true}: another run of the same scenario, same cast and
    // layout: the scene stays, only the model changes)
    let runCol = 0x4fb8ff;
    function setModel(m, layout, opts) {
      runCol = m.alt && m.alt.tags[m.branch] ? TONE[m.alt.tags[m.branch]] : 0x4fb8ff;
      if (opts && opts.keep && world && model && model.order.join() === m.order.join()) {
        model = m; L = layout;
        if (hbG) { world.remove(hbG.group); for (const d of hbG.divs) d.remove(); hbG = null; }
        return;
      }
      disposeWorld();
      hoverId = hoverFrame = null; glints.length = 0;
      model = m; L = layout; hbG = null;
      world = new T.Group(); scene.add(world);
      center = { x: L.bounds.w / 2, y: L.bounds.h / 2 };
      // board
      const bw = L.bounds.w + 6, bh = L.bounds.h + 6;
      // one shared base under the whole scene: plain, so the node frames and the blocks stay on top visually
      const board = new T.Mesh(new T.PlaneGeometry(bw, bh), new T.MeshStandardMaterial({ color: 0xffffff, map: null, emissive: 0xffffff, emissiveIntensity: 0.42, roughness: 0.85, metalness: 0, envMapIntensity: 0.1 }));
      board.material.map = board.material.emissiveMap = baseTexture();
      board.rotation.x = -Math.PI / 2; board.position.set(0, -0.002, 0);
      world.add(board);
      boardMat = board.material;
      // the run's tint over the board (additive; invisible on the baseline)
      const tint = new T.Mesh(board.geometry, new T.MeshBasicMaterial({ color: 0x000000, transparent: true, blending: T.AdditiveBlending, depthWrite: false }));
      tint.rotation.x = -Math.PI / 2; tint.position.set(0, -0.001, 0); tint.renderOrder = 1; world.add(tint);
      boardTint = tint.material; boardTint.visible = false;
      const ground = new T.Mesh(new T.PlaneGeometry(400, 400), new T.MeshStandardMaterial({ color: 0x05080c, roughness: 1 }));
      ground.rotation.x = -Math.PI / 2; ground.position.y = -0.02; world.add(ground);
      groundMat = ground.material;
      if (lastBg) setBackground(lastBg.bg, lastBg.board);
      // node frames: flat strips (crisp at any zoom) with pads at the corners
      // nested containers get the same frame, thinner and smaller (their scale), a little dimmer
      const frames = [...L.tops.map((t) => [L.blocks[t], 1, t]), ...Object.entries(L.subs || {}).map(([id, b]) => [b, b.s, id])];
      frameFills = {};
      for (const [b, k, fid] of frames) {
        // the space inside the frame: lit a little under the pointer, a glint runs across it on a click
        const fill = new T.Mesh(new T.PlaneGeometry(b.w, b.h), new T.MeshBasicMaterial({ color: 0x1c3a50, transparent: true, opacity: 0, depthWrite: false, blending: T.AdditiveBlending }));
        fill.rotation.x = -Math.PI / 2; fill.position.copy(W(b.x + b.w / 2, b.y + b.h / 2, (k < 1 ? 0.012 : 0.006) - 0.001)); fill.renderOrder = 2;
        fill.visible = false; world.add(fill);
        frameFills[fid] = { mesh: fill, b };
        const fm = new T.MeshBasicMaterial({ color: k < 1 ? 0x3aa8e6 : 0x4cc4ff, transparent: true, opacity: k < 1 ? 0.8 : 0.95 });
        const fw = 0.06 * Math.max(0.3, k), hy = k < 1 ? 0.012 : 0.006;
        for (const [cx, cy, sw, sh] of [[b.x + b.w / 2, b.y, b.w + fw, fw], [b.x + b.w / 2, b.y + b.h, b.w + fw, fw], [b.x, b.y + b.h / 2, fw, b.h], [b.x + b.w, b.y + b.h / 2, fw, b.h]]) {
          const strip = new T.Mesh(new T.PlaneGeometry(sw, sh), fm);
          strip.rotation.x = -Math.PI / 2; strip.position.copy(W(cx, cy, hy)); world.add(strip);
        }
        for (const [x, y] of [[b.x, b.y], [b.x + b.w, b.y], [b.x + b.w, b.y + b.h], [b.x, b.y + b.h]]) {
          const pad = new T.Mesh(new T.PlaneGeometry(0.2 * k, 0.2 * k), new T.MeshBasicMaterial({ color: 0x7fd8ff }));
          pad.rotation.x = -Math.PI / 2; pad.position.copy(W(x, y, hy + 0.002)); world.add(pad);
        }
      }
      // groups: an actor and its own things, in a thin frame (thinner and dimmer than a node's), no corner pads
      for (const b of Object.values(L.groups || {})) {
        const fm = new T.MeshBasicMaterial({ color: 0x5fb6e0, transparent: true, opacity: 0.55 });
        const fw = 0.022 * Math.max(0.4, b.s), hy = 0.009;
        for (const [cx, cy, sw, sh] of [[b.x + b.w / 2, b.y, b.w + fw, fw], [b.x + b.w / 2, b.y + b.h, b.w + fw, fw], [b.x, b.y + b.h / 2, fw, b.h], [b.x + b.w, b.y + b.h / 2, fw, b.h]]) {
          const strip = new T.Mesh(new T.PlaneGeometry(sw, sh), fm);
          strip.rotation.x = -Math.PI / 2; strip.position.copy(W(cx, cy, hy)); world.add(strip);
        }
      }
      // entities
      for (const id of m.order) {
        const d = m.decl[id];
        if (d.type === 'message') continue;
        const isTop = L.tops.includes(id);
        const blk = makeBlock(id, d.type, d.kind, isTop);
        blk.visible = false;
        world.add(blk);
        objs[id] = blk;
        label(id, d.kind === 'actor' ? (isTop ? 'actor' : 'sub') : 'obj');
      }
      // camera framing: isometric-like view from the front-left
      fitCamera();
      controls.update();
    }

    // Labels are HTML, so they do not grow with the scene by themselves: size them from the camera distance.
    // At the framing distance a label is LABEL_PX * class factor; zooming in makes it bigger, out smaller (clamped).
    const LABEL_PX = 15;
    const LOD_SIMPLE_PX = 30, LOD_FULL_PX = 42;   // on-screen size (px) of a nested block: plain below, full above
    const LABEL_K = { actor: 1.15, sub: 0.95, obj: 0.92, lnk: 0.85, msg: 0.95, hbev: 0.75, hbstep: 0.8 };
    let fitDist = 20;
    let labelMul = 1;
    let viewK = 1;   // labels shrink with a small player (an editor panel, an iframe): 0.6 … 1 of their size
    try { labelMul = +localStorage.getItem('execviz.labelScale') || 1; } catch (e) { /* file:// */ }
    function setLabelScale(m) { labelMul = Math.max(0.6, Math.min(2.5, m)); try { localStorage.setItem('execviz.labelScale', String(labelMul)); } catch (e) { /* ignore */ } return labelMul; }

    // the camera looks at a rectangle of the board (the whole scene, or the frame a step zooms onto)
    const VIEW_DIR = new T.Vector3(-0.42, 0.62, 0.66).normalize();
    // with the happens-before graph up: lower and more from the side, so time (up) reads as height
    const HB_DIR = new T.Vector3(-0.5, 0.28, 0.82).normalize();
    function camFor(rect) {
      const whole = !rect;
      rect = rect || L.bounds;
      const big = Math.max(rect.w, rect.h);
      const r = Math.hypot(rect.w, rect.h) / 2 + Math.min(1.5, 0.12 * big + 0.25);
      const vfov = (camera.fov * Math.PI) / 180;
      const hfov = 2 * Math.atan(Math.tan(vfov / 2) * camera.aspect);
      const dist = r / Math.sin(Math.min(vfov, hfov) / 2) * 0.66;
      const target = W(rect.x + rect.w / 2, rect.y + rect.h / 2, 0).add(new T.Vector3(0, 0, 0.4 * Math.min(1, big / 6)));
      return { dist, target, whole };
    }
    function aim(c) {
      camera.position.copy(c.target).add(VIEW_DIR.clone().multiplyScalar(c.dist));
      controls.target.copy(c.target);
      controls.update();
    }
    function fitCamera() {
      if (!L) return;
      const c = camFor(null);
      fitDist = c.dist;
      aim(c);
    }
    // back to the automatic camera (after the user orbited or zoomed by hand)
    // back to the automatic view: a quick flight (350 ms, ease-out) from wherever the user left the camera
    const RESET_MS = 350;
    function resetView(instant) {
      if (!userMoved) return;
      if (instant) { userMoved = false; camAnim = null; fitCamera(); return; }
      camAnim = { pos: camera.position.clone(), target: controls.target.clone(), t0: performance.now() };
    }

    // the background follows the run on screen (the app eases it over 1 s): bg = [r, g, b] 0..255, board = colour
    // multipliers of the board under the scene
    let boardMat = null, groundMat = null, boardTint = null, lastBg = null;
    // (tone mapping darkens dark colours a lot, so the tint is made stronger here; the board gets it as a glow over it)
    const BG0 = [5, 8, 12];
    function setBackground(bg, board) {
      lastBg = { bg, board };
      const d = bg.map((v, i) => v - BG0[i]);
      const c = new T.Color().setRGB(...bg.map((v, i) => Math.min(255, BG0[i] + d[i] * 2.2) / 255), T.SRGBColorSpace);
      scene.background.copy(c); scene.fog.color.copy(c);
      if (groundMat) groundMat.color.copy(c);
      if (boardTint) { boardTint.color.setRGB(...d.map((v) => Math.max(0, v) * 2.6 / 255), T.SRGBColorSpace); boardTint.visible = d.some((v) => v > 0.5); }
    }
    // a moving stripe along a message's path: the way it goes reads at a glance
    let stripeTex = null;
    function stripe() {
      if (stripeTex) return stripeTex;
      const c = document.createElement('canvas'); c.width = 128; c.height = 4;
      const g = c.getContext('2d');
      const gr = g.createLinearGradient(0, 0, 128, 0);
      gr.addColorStop(0, 'rgba(255,255,255,0.35)'); gr.addColorStop(0.55, 'rgba(255,255,255,0.55)'); gr.addColorStop(0.8, 'rgba(255,255,255,1)'); gr.addColorStop(1, 'rgba(255,255,255,0.35)');
      g.fillStyle = gr; g.fillRect(0, 0, 128, 4);
      stripeTex = new T.CanvasTexture(c); stripeTex.wrapS = T.RepeatWrapping; stripeTex.colorSpace = T.SRGBColorSpace;
      return stripeTex;
    }
    function routeFor(key, a, b, color, kind) {
      let r = routes[key];
      const sig = `${a.x.toFixed(2)},${a.z.toFixed(2)},${b.x.toFixed(2)},${b.z.toFixed(2)}`;
      if (r && r.sig === sig) return r;
      if (r) { world.remove(r.mesh); r.mesh.geometry.dispose(); if (r.mesh.material.map) r.mesh.material.map.dispose(); if (r.glow) { world.remove(r.glow); r.glow.geometry.dispose(); } }
      const curve = kind === 'link' ? arcCurve(a, b, 0.35 + a.distanceTo(b) * 0.06) : arcCurve(a, b);
      const msg = kind !== 'link';
      const geo = new T.TubeGeometry(curve, 64, msg ? 0.045 : 0.036, 8, false);
      // a link's core is drawn opaque-ish, not added to the background, so its kind colour reads true on any run's tint
      const mat = new T.MeshBasicMaterial({ color, transparent: true, opacity: 0, blending: msg ? T.AdditiveBlending : T.NormalBlending, depthWrite: false });
      if (msg) { mat.map = stripe().clone(); mat.map.needsUpdate = true; mat.map.repeat.set(Math.max(1, Math.round(curve.getLength() * 1.6)), 1); }
      const mesh = new T.Mesh(geo, mat);
      world.add(mesh);
      // a soft wide glow around a message's path (a link: a narrower one, so it reads on any background)
      let glow = null;
      {
        glow = new T.Mesh(new T.TubeGeometry(curve, 48, msg ? 0.12 : 0.085, 8, false), new T.MeshBasicMaterial({ color, transparent: true, opacity: 0, blending: T.AdditiveBlending, depthWrite: false }));
        world.add(glow);
      }
      r = routes[key] = { mesh, glow, curve, sig, seen: 0 };
      return r;
    }

    const msgPool = [];
    function msgSphere(i) {
      if (!msgPool[i]) {
        const s = new T.Mesh(new T.SphereGeometry(0.14, 20, 14), new T.MeshBasicMaterial({ color: 0xa8dcef, transparent: true }));
        const halo = new T.Mesh(new T.SphereGeometry(0.3, 16, 12), new T.MeshBasicMaterial({ color: 0x4fd8ff, transparent: true, opacity: 0.25, blending: T.AdditiveBlending, depthWrite: false }));
        s.add(halo); s.userData.halo = halo;
        world.add(s); msgPool[i] = s;
      }
      return msgPool[i];
    }

    const flashPool = [];
    function flashRing(i) {
      if (!flashPool[i]) {
        const m = new T.Mesh(new T.RingGeometry(0.8, 0.95, 64), new T.MeshBasicMaterial({ color: TONE.bad, transparent: true, opacity: 0, side: T.DoubleSide, blending: T.AdditiveBlending, depthWrite: false }));
        m.rotation.x = -Math.PI / 2; m.position.y = 0.03; world.add(m); flashPool[i] = m;
      }
      return flashPool[i];
    }

    const tmp = new T.Vector3();
    // k: the scale of the thing labelled (nested containers are smaller); a label too small to read is hidden,
    // so the details inside a nested container show up only when the camera comes close to it
    function place(div, v3, show, k = 1) {
      if (!show) { div.style.display = 'none'; return; }
      tmp.copy(v3).project(camera);
      if (tmp.z > 1) { div.style.display = 'none'; return; }
      const d = Math.max(0.05, v3.distanceTo(camera.position));
      const near = Math.pow(fitDist * k / d, 0.7);
      if (near < 0.9) { div.style.display = 'none'; return; }
      const r = renderer.domElement.getBoundingClientRect();
      div.style.display = '';
      const zoom = Math.max(0.85, Math.min(2.4, near));
      const cl = div.classList;
      const cls = cl.contains('actor') ? 'actor' : cl.contains('sub') ? 'sub' : cl.contains('lnk') ? 'lnk' : cl.contains('msg') ? 'msg' : cl.contains('hbev') ? 'hbev' : cl.contains('hbstep') ? 'hbstep' : 'obj';
      const fs = (Math.round(LABEL_PX * LABEL_K[cls] * zoom * labelMul * viewK * 2) / 2) + 'px';
      if (div._fs !== fs) { div.style.fontSize = fs; div._fs = fs; }
      const sx = ((tmp.x + 1) / 2) * r.width, sy = ((1 - tmp.y) / 2) * r.height;
      div.style.transform = `translate(-50%, -100%) translate(${sx}px, ${sy}px)`;
      // the box it takes on screen (estimated from its text, no layout read), for labels placed after it
      const px = parseFloat(fs), w = Math.max(1, (div.textContent || '').length) * px * 0.62;
      const box = { x0: sx - w / 2, x1: sx + w / 2, y0: sy - px * 1.3, y1: sy };
      occupied.push(box);
      return box;
    }
    // the labels placed in this frame: a link's label tries a few spots along its link and stays hidden where every
    // one of them covers a label placed before it (blocks and their states first)
    const occupied = [];
    const hits = (b) => occupied.some((o) => o !== b && b.x0 < o.x1 && o.x0 < b.x1 && b.y0 < o.y1 && o.y0 < b.y1);
    // must: a label that matters (a wait, a link of the step in focus) is shown anyway, at its middle
    function placeOnCurve(div, curve, show, k, must) {
      for (const t of [0.5, 0.36, 0.64, 0.24, 0.76]) {
        const b = place(div, curve.getPoint(t), show, k);
        if (!b) return;
        if (!hits(b)) return;
        occupied.pop();
      }
      if (must) place(div, curve.getPoint(0.5), show, k); else div.style.display = 'none';
    }

    const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;');

    // ---- happens-before graph in space-time: every actor (lane) grows a thread up from its block, time goes up,
    // an event is a bead on its thread, messages / sync / "after" are slanted arrows between threads, the paths that
    // prove the claims are green; the step in play is a translucent slab across the board at its height.
    const HBC = { lane: 0x3a8fd0, msg: 0x4fd8ff, sync: 0xffb547, after: 0xc79bff, ev: 0xbfe3ff, named: 0xffffff, claim: 0x46e08c, slab: 0x4fd8ff };
    let hbOpt = null;   // null | {step, final}
    let hbG = null;     // the built graph for the current model
    function setHB(o) {
      hbOpt = o || null;
      if (!hbOpt && hbG) {
        hbG.group.visible = false;
        for (const d of hbG.divs) d.style.display = 'none';
      }
    }
    function hbArrow(group, a, b, color, radius, opacity, side) {
      const mid = a.clone().add(b).multiplyScalar(0.5);
      mid.y += 0.1;
      if (side) mid.x += side; // same thread: bow out sideways so it does not hide in the thread
      const curve = new T.QuadraticBezierCurve3(a, mid, b);
      const mat = new T.MeshBasicMaterial({ color, transparent: true, opacity, blending: T.AdditiveBlending, depthWrite: false });
      const tube = new T.Mesh(new T.TubeGeometry(curve, 24, radius, 6, false), mat);
      const cone = new T.Mesh(new T.ConeGeometry(radius * 2.8, radius * 8, 10), mat);
      const tan = curve.getTangent(1);
      cone.position.copy(b).addScaledVector(tan, -radius * 6);
      cone.quaternion.setFromUnitVectors(new T.Vector3(0, 1, 0), tan);
      group.add(tube); group.add(cone);
      return { mat, base: opacity, tube, cone };
    }
    function buildHB() {
      const hb = model.hb;
      const E = root.ExecViz && root.ExecViz.engine, HB = root.ExecViz && root.ExecViz.hb;
      if (!hb || !hb.events.length || !E || !HB) return null;
      const group = new T.Group();
      world.add(group);
      // where every lane stands: its place on the board once its first event has happened
      const base = {};
      for (const id of hb.lanes) {
        const ev = hb.events.find((e) => e.lane === id);
        const snap = model.snaps[Math.min(model.snaps.length - 1, ev.step + 1)] || model.snaps[0];
        const p = E.posOf(model, L, snap, id) || { x: L.bounds.w / 2, y: L.bounds.h / 2, s: 1 };
        const u = objs[id] && objs[id].userData;
        base[id] = { v: W(p.x, p.y, 0), h: (u ? u.size[1] : 0.5) * (p.s || 1) + (u && u.isTop ? 0 : 0.02) };
      }
      const cols = HB.columns(hb);
      const top = 1.9;
      const DY = Math.max(0.22, Math.min(0.5, Math.max(L.bounds.w, L.bounds.h) * 0.6 / Math.max(1, cols.width)));
      const height = (cols.width - 1) * DY;
      const P = (i) => { const e = hb.events[i], b = base[e.lane]; return new T.Vector3(b.v.x, top + cols.x[i] * DY, b.v.z); };
      // threads
      for (const id of hb.lanes) {
        const b = base[id], h = top + height + 0.3 - b.h;
        const g = new T.CylinderGeometry(0.018, 0.018, h, 8); g.translate(0, h / 2, 0);
        const th = new T.Mesh(g, new T.MeshBasicMaterial({ color: HBC.lane, transparent: true, opacity: 0.55, depthWrite: false }));
        th.position.set(b.v.x, b.h, b.v.z); group.add(th);
      }
      // edges across threads (program order is the thread itself)
      const edges = [];
      for (const e of hb.edges) {
        if (e.type === 'po') continue;
        const a = P(e.from), b = P(e.to);
        const same = hb.events[e.from].lane === hb.events[e.to].lane;
        edges.push({ to: e.to, ...hbArrow(group, a, b, HBC[e.type] || HBC.after, 0.03, 0.9, same ? 0.35 : 0) });
      }
      // the claims' paths, green and thicker, on top
      const claimSegs = [], onPath = new Set();
      for (const c of hb.claims || []) {
        const p = c.path || [];
        for (let k = 0; k + 1 < p.length; k++) {
          onPath.add(p[k]); onPath.add(p[k + 1]);
          const same = hb.events[p[k]].lane === hb.events[p[k + 1]].lane;
          const s = same ? (() => {
            const a = P(p[k]), b = P(p[k + 1]);
            const mat = new T.MeshBasicMaterial({ color: HBC.claim, transparent: true, opacity: 0.9, blending: T.AdditiveBlending, depthWrite: false });
            const geo = new T.CylinderGeometry(0.045, 0.045, Math.max(0.01, b.y - a.y), 8); geo.translate(0, (b.y - a.y) / 2, 0);
            const m = new T.Mesh(geo, mat); m.position.copy(a); group.add(m);
            return { mat, base: 0.9, tube: m };
          })() : hbArrow(group, P(p[k]), P(p[k + 1]), HBC.claim, 0.045, 0.9, 0);
          claimSegs.push({ to: p[k + 1], ...s });
        }
      }
      // beads
      const beads = [], divs = [];
      for (const ev of hb.events) {
        const named = !!ev.name;
        const color = onPath.has(ev.i) ? HBC.claim : named ? HBC.named : HBC.ev;
        const m = new T.Mesh(new T.SphereGeometry(named ? 0.1 : 0.065, 16, 12), new T.MeshBasicMaterial({ color, transparent: true, opacity: 1 }));
        m.position.copy(P(ev.i)); group.add(m);
        let div = null;
        if (named) { div = label('H:' + ev.i, 'hbev'); div.textContent = ev.name; div.title = ev.text || ''; divs.push(div); }
        beads.push({ ev, m, div });
      }
      // the step in play: a slab across the board at its height band
      const steps = Object.keys(cols.stepStart).map(Number);
      const band = {};
      steps.forEach((s, j) => {
        const a = cols.stepStart[s], b2 = j + 1 < steps.length ? cols.stepStart[steps[j + 1]] : cols.width;
        band[s] = [top + (a - 0.5) * DY, top + (b2 - 0.5) * DY];
      });
      const sg = new T.BoxGeometry(L.bounds.w + 2, 1, L.bounds.h + 2);
      const slab = new T.Mesh(sg, new T.MeshBasicMaterial({ color: HBC.slab, transparent: true, opacity: 0.035, blending: T.AdditiveBlending, depthWrite: false }));
      const out = new T.LineSegments(new T.EdgesGeometry(sg), new T.LineBasicMaterial({ color: HBC.slab, transparent: true, opacity: 0.35, blending: T.AdditiveBlending, depthWrite: false }));
      slab.add(out);
      group.add(slab);
      // the time axis at the back-left corner, with the step numbers up it
      const ax = W(-0.6, -0.6, 0);
      const ag = new T.CylinderGeometry(0.012, 0.012, top + height + 0.3, 6); ag.translate(0, (top + height + 0.3) / 2, 0);
      const axis = new T.Mesh(ag, new T.MeshBasicMaterial({ color: 0x5b7890, transparent: true, opacity: 0.6 }));
      axis.position.copy(ax); group.add(axis);
      const stepDivs = {};
      for (const s of steps) { const d = label('HS:' + s, 'hbstep'); d.textContent = String(s + 1); stepDivs[s] = d; divs.push(d); }
      return { group, beads, edges, claimSegs, slab, band, stepDivs, divs, ax, top, height, DY };
    }
    function updateHB(fr) {
      if (!hbOpt) return;
      if (!hbG) hbG = buildHB();
      if (!hbG) return;
      hbG.group.visible = true;
      const focus = hbOpt.final || hbOpt.step == null || hbOpt.step < 0 ? null : hbOpt.step;
      const seen = (i) => focus == null || model.hb.events[i].step <= focus;
      const pulse = 1 + 0.35 * (0.5 + 0.5 * Math.sin(time * 5));
      for (const b of hbG.beads) {
        const v = seen(b.ev.i), now = focus != null && b.ev.step === focus;
        b.m.material.opacity = v ? 1 : 0.18;
        b.m.scale.setScalar(now ? pulse : 1);
        if (b.div) { b.div.style.opacity = v ? 1 : 0.35; place(b.div, b.m.position.clone().add(new T.Vector3(0, 0.14, 0)), true, 2); }
      }
      for (const e of hbG.edges) e.mat.opacity = seen(e.to) ? e.base : 0.1;
      for (const c of hbG.claimSegs) { const v = seen(c.to); c.tube.visible = v; if (c.cone) c.cone.visible = v; }
      const bd = focus != null ? hbG.band[focus] : null;
      hbG.slab.visible = !!bd;
      if (bd) { hbG.slab.scale.y = Math.max(0.05, bd[1] - bd[0]); hbG.slab.position.set(0, (bd[0] + bd[1]) / 2, 0); }
      for (const [s, d] of Object.entries(hbG.stepDivs)) {
        d.classList.toggle('cur', focus != null && +s === focus);
        const [y0, y1] = hbG.band[s];
        place(d, new T.Vector3(hbG.ax.x - 0.15, (y0 + y1) / 2, hbG.ax.z), true, 2);
      }
    }

    let lastFr = null;
    // the pointer over the scene: the block under it a little brighter; a click: a glint runs across it
    let hoverId = null, hoverFrame = null, frameFills = {};
    const glints = [];                    // {g, mesh, t0}
    const GLINT_S = 0.55;
    function glintMat(size) {
      return new T.ShaderMaterial({
        uniforms: { t: { value: 0 }, size: { value: new T.Vector3(size[0], size[1], size[2]) } },
        vertexShader: 'varying vec3 vP; void main(){ vP = position; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
        // a bright band that sweeps diagonally across the block, from its lower left to its upper right
        fragmentShader: 'uniform float t; uniform vec3 size; varying vec3 vP; void main(){ vec3 q = vP / size + 0.5; float d = (q.x + q.y * 1.3 + q.z * 0.4) / 2.7; float c = t * 1.5 - 0.25; float b = exp(-pow((d - c) / 0.07, 2.0)); float fade = 1.0 - smoothstep(0.75, 1.0, t); gl_FragColor = vec4(vec3(1.0, 0.97, 0.85) * b * 0.9 * fade, 1.0); }',
        transparent: true, depthWrite: false, depthTest: false, blending: T.AdditiveBlending, side: T.DoubleSide
      });
    }
    function hover(cx, cy) {
      const h = cx == null ? null : pick(cx, cy);
      const id = h && !h.frame && (h.kind === 'actor' || h.kind === 'object') ? h.id : null;
      const fid = h && h.frame ? h.id : null;
      renderer.domElement.style.cursor = h ? 'pointer' : '';
      if (id === hoverId && fid === hoverFrame) return;
      if (hoverFrame && frameFills[hoverFrame]) frameFills[hoverFrame].mesh.visible = false;
      hoverId = id; hoverFrame = fid;
      if (fid && frameFills[fid]) { frameFills[fid].mesh.visible = true; frameFills[fid].mesh.material.opacity = 1; }
      if (onChange) onChange();
    }
    function glint(id, frame) {
      const ff = frame && frameFills[id];
      if (ff) {                           // the space inside a frame: the glint runs across the plane
        const p = ff.mesh, mesh = new T.Mesh(p.geometry, glintMat([ff.b.w, ff.b.h, 1]));
        mesh.rotation.copy(p.rotation); mesh.position.copy(p.position); mesh.renderOrder = 10;
        world.add(mesh);
        glints.push({ g: world, mesh, t0: performance.now(), shared: true });
        if (onChange) onChange();
        return;
      }
      const g = objs[id];
      if (!g) return;
      const u = g.userData, geo = u.glass && u.glass.geometry;
      if (!geo) return;
      const mesh = new T.Mesh(geo, glintMat(u.size));
      mesh.position.copy(u.glass.position);
      mesh.renderOrder = 10;
      g.add(mesh);
      glints.push({ g, mesh, t0: performance.now() });
      if (onChange) onChange();
    }
    function glintsTick() {
      const now = performance.now();
      for (let i = glints.length - 1; i >= 0; i--) {
        const x = glints[i], t = (now - x.t0) / 1000 / GLINT_S;
        if (t >= 1) { x.g.remove(x.mesh); x.mesh.material.dispose(); glints.splice(i, 1); continue; }
        x.mesh.material.uniforms.t.value = t;
      }
    }
    // what is under a point of the screen (client coordinates), as the camera sees the scene now (its zoom, turn,
    // position): a message (its sphere), a link (its curve), a block (its box; the innermost one); null: nothing
    function pick(cx, cy) {
      const fr = lastFr;
      if (!fr) return null;
      const r = renderer.domElement.getBoundingClientRect();
      const x = cx - r.left, y = cy - r.top;
      const scr = (v) => { const p = v.clone().project(camera); return p.z > 1 ? null : { x: ((p.x + 1) / 2) * r.width, y: ((1 - p.y) / 2) * r.height }; };
      const dist = (a) => (a ? Math.hypot(a.x - x, a.y - y) : Infinity);
      let best = null;
      for (const m of fr.msgs) {
        const rt = routes['M:' + m.id];
        if (m.alpha < 0.05 || !rt) continue;
        const d = dist(scr(rt.curve.getPoint(Math.max(0, Math.min(1, m.t)))));
        if (d < 18 && (!best || d < best.d)) best = { kind: 'message', id: m.id, d };
      }
      if (best) return { kind: best.kind, id: best.id };
      for (const l of fr.links) {
        const rt = routes['L:' + l.id];
        if (l.alpha < 0.05 || !rt) continue;
        let prev = null;
        for (let i = 0; i <= 24; i++) {
          const p = scr(rt.curve.getPoint(i / 24));
          if (p && prev) {              // the distance to the segment prev-p
            const vx = p.x - prev.x, vy = p.y - prev.y, len = vx * vx + vy * vy || 1;
            const t = Math.max(0, Math.min(1, ((x - prev.x) * vx + (y - prev.y) * vy) / len));
            const d = Math.hypot(prev.x + vx * t - x, prev.y + vy * t - y);
            if (d < 7 && (!best || d < best.d)) best = { kind: 'link', id: l.id, d };
          }
          prev = p;
        }
      }
      if (best) return { kind: best.kind, id: best.id };
      const box = new T.Box3();
      for (const e of fr.ents) {
        const g = objs[e.id];
        if (!g || !g.visible || e.alpha < 0.05) continue;
        box.setFromObject(g);
        if (box.isEmpty()) continue;
        let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity, ok = false;
        for (const cx3 of [box.min.x, box.max.x]) for (const cy3 of [box.min.y, box.max.y]) for (const cz3 of [box.min.z, box.max.z]) {
          const p = scr(new T.Vector3(cx3, cy3, cz3));
          if (!p) continue;
          ok = true; x0 = Math.min(x0, p.x); x1 = Math.max(x1, p.x); y0 = Math.min(y0, p.y); y1 = Math.max(y1, p.y);
        }
        if (!ok || x < x0 || x > x1 || y < y0 || y > y1) continue;
        const area = (x1 - x0) * (y1 - y0);
        if (!best || area < best.area) best = { kind: e.kind === 'actor' ? 'actor' : 'object', id: e.id, area };
      }
      if (best) return { kind: best.kind, id: best.id };
      // the space inside a frame (a node, a nested container): the smallest frame around the point
      for (const [fid, ff] of Object.entries(frameFills)) {
        const e = fr.ents.find((x) => x.id === fid);
        if (e && e.alpha < 0.05) continue;
        const b = ff.b, q = [[b.x, b.y], [b.x + b.w, b.y], [b.x + b.w, b.y + b.h], [b.x, b.y + b.h]].map(([a, c]) => scr(W(a, c, 0)));
        if (q.some((v) => !v)) continue;
        let inside = false;               // point in the projected quad
        for (let i = 0, j = 3; i < 4; j = i++) if ((q[i].y > y) !== (q[j].y > y) && x < ((q[j].x - q[i].x) * (y - q[i].y)) / (q[j].y - q[i].y) + q[i].x) inside = !inside;
        if (!inside) continue;
        const area = b.w * b.h;
        if (!best || area < best.area) best = { kind: e && e.kind !== 'actor' ? 'object' : 'actor', id: fid, area, frame: true };
      }
      return best ? { kind: best.kind, id: best.id, frame: true } : null;
    }

    function render(fr, dt = 0.016) {
      if (!model) return;
      lastFr = fr;
      time += dt;
      glintsTick();
      const seen = new Set();
      const pos = {};
      occupied.length = 0;
      for (const e of fr.ents) {
        const g = objs[e.id];
        if (!g) continue;
        seen.add(e.id);
        const u = g.userData;
        g.visible = e.alpha > 0.01;
        const down = e.kind === 'actor' && ['down', 'stopped'].includes(e.state);
        const lift = u.isTop ? 0 : u.kind === 'actor' ? 0.02 : 0.02;
        g.position.copy(W(e.x, e.y, lift));
        if (u.isTop) g.position.y = 0;
        const es = e.s || 1;   // smaller inside a nested container
        const s = es * (e.phase === 'appearing' ? 0.6 + 0.4 * e.alpha : e.phase === 'vanishing' ? (e.lost ? 1 + 0.25 * (1 - e.alpha) : 0.6 + 0.4 * e.alpha) : 1);
        g.scale.setScalar(s);
        pos[e.id] = g.position.clone().setY(u.size[1] * s * (u.isTop ? 1 : 1));
        const good = e.succeeded && !e.violated && !e.lost;
        const toneHex = e.violated || e.lost ? TONE.bad : good ? TONE.good : e.kind === 'actor' && e.state === 'up' ? TONE.ok : TONE[e.tone] || TONE.neutral;
        // alternatives: what is not in the baseline is violet, what only the baseline has is grey (the other run's part
        // is dimmed but keeps that colour). A plain block shows it in its lines: the circuit of a chip cube, the edges of
        // the others. A block that shows its state (green / orange / red) keeps it, and its side faces show the mark.
        const stateful = !!(e.violated || e.lost || good || toneHex === TONE.bad || toneHex === TONE.warn || toneHex === TONE.progress);
        const dtag = e.diff && !stateful ? e.diff : null;
        const col = new T.Color(dtag ? TONE[dtag] : toneHex);
        const sideTag = e.diff && stateful ? e.diff : null;
        u.sides.visible = !!sideTag;
        if (sideTag) { const sm = [].concat(u.sides.material)[0]; sm.color.set(TONE[sideTag]); sm.opacity = (sideTag === 'removed' ? 0.3 : 0.38) * e.alpha; }
        if (u.pcb) {
          const want = dtag || 'base';
          if (u.pcbTag !== want) { u.pcbTag = want; const tx = u.pcb(want); u.core.material.map = u.core.material.emissiveMap = tx; u.core.material.needsUpdate = true; }
        }
        const pulse = e.pulse || 0;
        const vio = e.violated ? 0.6 + 0.4 * Math.sin(time * 5) : 0;
        if (u.coreEdges) {
          // chip cube: keep the PCB colours, tint only for warnings and failures
          const strong = toneHex === TONE.bad || toneHex === TONE.warn;
          u.core.material.emissive.set(0xffffff).lerp(col, strong ? 0.85 : dtag ? 0 : 0.15);
          u.coreEdges.material.color.copy(col).lerp(new T.Color(0xffffff), e.ghost || dtag ? 0.1 : strong ? 0.3 : 0.55);
          // opaque while fully visible, so the refracting glass picks the edges up too
          u.coreEdges.material.opacity = e.alpha * (down ? 0.35 : 1);
          u.coreEdges.material.transparent = u.coreEdges.material.opacity < 0.999;
        } else u.core.material.emissive.copy(col);   // the inner slab of a plain object: its state colour, or the mark
        u.core.material.emissiveIntensity = (down ? 0.08 : u.coreEdges ? 1.3 : 0.35) + pulse * 0.7 + vio * 0.45 + (e.hot ? 0.15 : 0);
        u.edges.material.color.copy(col).lerp(new T.Color(0xffffff), e.ghost || dtag ? 0.08 : 0.6);
        u.edges.material.opacity = e.ghost ? GHOST_EDGE : (dtag ? 1 : 0.75 + (e.hot ? 0.25 : 0) + pulse * 0.25) * e.alpha * (down ? 0.4 : 1);
        u.edges.material.transparent = true;
        // Refraction (transmission) blurs what is inside when the block is small on screen, so it is
        // switched on only for blocks that are big enough to show it; small ones get clear glass.
        const px = (Math.max(u.size[0], u.size[1]) / Math.max(0.1, camera.position.distanceTo(g.position))) / Math.tan((camera.fov * Math.PI) / 360) * (renderer.domElement.clientHeight / 2);
        // level of detail: a nested block small on screen is drawn as its plain stand-in (with hysteresis, so it does
        // not flicker at the threshold)
        if (u.simple) {
          const spx = px * s;
          const lod = u.lod === 'simple' ? (spx > LOD_FULL_PX ? 'full' : 'simple') : (spx < LOD_SIMPLE_PX ? 'simple' : 'full');
          if (u.lod !== lod) {
            u.lod = lod;
            u.simple.visible = lod === 'simple';
            for (const o of u.full) o.visible = lod === 'full';
          }
          if (lod === 'simple') {
            u.simple.material.color.copy(col).multiplyScalar(down ? 0.3 : 0.55);
            u.simple.material.emissive.copy(col);
            u.simple.material.emissiveIntensity = (down ? 0.08 : 0.3) + pulse * 0.6 + vio * 0.5 + (e.hot ? 0.15 : 0);
            u.simple.material.opacity = e.alpha;
            u.simpleEdges.material.color.copy(col).lerp(new T.Color(0xffffff), e.ghost ? 0 : 0.45);
            u.simpleEdges.material.opacity = e.ghost ? GHOST_EDGE : e.alpha * (down ? 0.4 : 0.9);
          }
        }
        const refract = px > 150;
        if (u.refract !== refract) {
          u.refract = refract;
          u.glass.material.transmission = refract ? 1 : 0;
          u.glass.material.needsUpdate = true;
        }
        u.glass.material.opacity = (refract ? GLASS_OPACITY : 0.16) * e.alpha;
        u.rim.material.uniforms.opacity.value = e.alpha;
        u.glass.material.color.set(e.violated ? 0xf0b4bc : 0xffffff);
        u.rim.material.uniforms.color.value.set(e.violated ? TONE.bad : good ? TONE.good : 0x8fe4ff);
        u.core.material.transparent = e.alpha < 1; u.core.material.opacity = e.alpha;
        if (u.sym) { u.sym.material.opacity = e.alpha; u.sym.material.color.set(dtag ? TONE[dtag] : 0xffffff); }
        u.ring.material.color.set(toneHex);
        u.ring.material.opacity = Math.max(vio * 0.55, good ? 0.4 + 0.1 * Math.sin(time * 2) : 0, e.hot ? 0.22 : 0, pulse * 0.5) * e.alpha;
        u.ring.scale.setScalar(Math.max(u.size[0], u.size[2]) * (1.1 + (e.violated ? 0.15 * Math.sin(time * 5) : 0) + pulse * 0.4));
        if (fr.highlight === e.id || (fr.points && fr.points.includes(e.id))) { // intro: this actor is being introduced; or the host points at it
          u.ring.material.color.set(0x7fe0ff);
          u.ring.material.opacity = (0.7 + 0.3 * Math.sin(time * 4)) * e.alpha;
          u.ring.scale.setScalar(Math.max(u.size[0], u.size[2]) * (1.3 + 0.06 * Math.sin(time * 4)));
        }
        // a small block's ring would be a hairline: never thinner than RING_MIN_PX on screen
        if (u.ring.material.opacity > 0.005) {
          const outerPx = 0.72 * u.ring.scale.x * s * px / Math.max(u.size[0], u.size[1]);
          const f = Math.min(0.6, Math.max(0.1 / 0.72, RING_MIN_PX / Math.max(1, outerPx)));
          const b = Math.round(f * 50);
          if (u.ringB !== b) { u.ringB = b; u.ring.geometry.dispose(); u.ring.geometry = new T.RingGeometry(0.72 * (1 - b / 50), 0.72, 48); }
        }
        u.cross.material.opacity = (down || e.lost ? 0.75 : 0) * e.alpha;
        u.cross.visible = u.cross.material.opacity > 0.01; // hidden lines still show through the refracting glass
        u.check.material.opacity = (good && !down ? 0.95 : 0) * e.alpha;
        u.check.visible = u.check.material.opacity > 0.01;
        if (e.kind === 'actor' && e.state === 'paused') u.core.material.emissiveIntensity *= 0.35 + 0.25 * Math.sin(time * 3);
        if (hoverId === e.id && !u.hoverShell && u.glass) {
          const m = new T.Mesh(u.glass.geometry, new T.MeshBasicMaterial({ color: 0x2f5872, transparent: true, depthWrite: false, blending: T.AdditiveBlending }));
          m.position.copy(u.glass.position); m.renderOrder = 9;
          g.add(m); u.hoverShell = m;
        }
        if (u.hoverShell) { u.hoverShell.visible = hoverId === e.id; u.hoverShell.material.opacity = e.alpha; }
        if (hoverId === e.id) {           // under the pointer: a little brighter
          u.core.material.emissiveIntensity *= 1.35;
          u.edges.material.opacity = Math.min(1, u.edges.material.opacity + 0.3);
          u.rim.material.uniforms.color.value.lerp(new T.Color(0xffffff), 0.5);
          u.rim.material.uniforms.opacity.value = e.alpha * 2.2;
        }

        const div = labels[e.id];
        if (div) {
          const st = e.state && !(e.kind === 'actor' && e.state === 'up') ? `<span class="st t-${e.violated ? 'bad' : good ? 'good' : e.tone}">${good ? '✓ ' : ''}${esc(e.state)}</span>` : '';
          const at = e.attrs && Object.keys(e.attrs).length ? `<span class="at">${Object.entries(e.attrs).map(([k, v]) => esc(k) + ': ' + esc(v)).join(' · ')}</span>` : '';
          const dg = e.diff ? `<span class="df df-${e.diff}">${e.diff === 'removed' ? '−' : '+'}</span>` : '';
          const ch = e.changed ? `<span class="chg">${esc(e.changed.before)} → ${esc(e.changed.after)}</span>` : '';
          const html = `${dg}<b>${good && !st ? '✓ ' : ''}${esc(e.name)}</b><i>${esc(e.type)}</i>${st}${at}${ch}`;
          if (div._h !== html) { div.innerHTML = html; div._h = html; }
          div.style.opacity = e.ghost ? GHOST_LABEL : e.alpha * (down ? 0.6 : 1);
          div.classList.toggle('ghost', !!e.ghost);
          div.classList.toggle('g-added', e.ghost && e.diff === 'added'); div.classList.toggle('g-added2', e.ghost && e.diff === 'added2'); div.classList.toggle('g-removed', e.ghost && e.diff === 'removed');
          div.classList.toggle('hot', !!e.hot);
          div.classList.toggle('vio', !!e.violated);
          div.classList.toggle('good', good);
          // a nested container's own name is read at the scale of the frame around it, so it shows before its contents
          const sub = L.subs && L.subs[e.id], lk = sub ? (L.subs[sub.parent] ? L.subs[sub.parent].s : 1) : es;
          // a block drawn as its plain stand-in has no label either (a nested frame keeps its name: it is the frame's title)
          place(div, pos[e.id].clone().add(new T.Vector3(0, (u.isTop ? 0.35 : 0.12) * es, 0)), e.alpha > 0.05 && (u.lod !== 'simple' || !!sub), lk);
        }
      }
      for (const [id, g] of Object.entries(objs)) if (!seen.has(id)) { g.visible = false; if (labels[id]) labels[id].style.display = 'none'; }

      // links
      for (const r of Object.values(routes)) r.seen = 0;
      // the links of the step in focus and the waits take the free spots for their labels first
      const rank = (l) => (l.hot ? 0 : 2) + (l.type === 'waits' ? 0 : 1);
      for (const l of fr.links.slice().sort((x, y) => rank(x) - rank(y))) {
        if (!pos[l.from] || !pos[l.to]) continue;
        const warn = l.type === 'waits';
        // every link is plainly visible, always in the saturated colour of its kind (holds, waits, refers... differ);
        // a run's own link (or a baseline-only one) keeps it and gets a sheath of the mark (violet / grey) around it;
        // a message in flight stays the brightest thing (wider glow, running stripe)
        const lc = LINK_COL[l.type] || LINK_COL.refers;
        const r = routeFor('L:' + l.id, pos[l.from], pos[l.to], lc, 'link');
        r.seen = 1;
        r.mesh.material.color.set(lc);
        r.mesh.material.opacity = l.alpha * (warn ? 0.85 + 0.15 * Math.sin(time * 6) : l.hot ? 1 : 0.85);
        if (r.glow) { r.glow.material.color.set(l.diff ? TONE[l.diff] : lc); r.glow.material.opacity = l.alpha * (l.diff ? 0.2 : l.hot || warn ? 0.14 : 0.09); }
        const div = labels['L:' + l.id] || label('L:' + l.id, warn ? 'lnk warn' : 'lnk');
        div.classList.toggle('df-added', l.diff === 'added'); div.classList.toggle('df-added2', l.diff === 'added2'); div.classList.toggle('df-removed', l.diff === 'removed');
        div.textContent = l.type + (l.label ? ': ' + l.label : '');
        div.style.opacity = l.ghost ? GHOST_LABEL : l.alpha;
        placeOnCurve(div, r.curve, l.alpha > 0.05, Math.min(objs[l.from] ? objs[l.from].scale.x : 1, objs[l.to] ? objs[l.to].scale.x : 1), warn || l.hot);
      }
      // messages
      let mi = 0;
      for (const m of fr.msgs) {
        const a = pos[m.from] || W(m.x1, m.y1, 0.6), b = pos[m.to] || W(m.x2, m.y2, 0.6);
        const r = routeFor('M:' + m.id, a, b, 0x4fd8ff, 'msg');
        r.seen = 1;
        // the path in the colour of the run (baseline blue, alternatives violet / emerald), a stripe running along it
        const col = m.status === 'dropped' ? TONE.bad : m.ghost && m.diff ? TONE[m.diff] : m.status === 'inflight' ? TONE.warn : runCol;
        r.mesh.material.color.set(col);
        r.mesh.material.opacity = (m.ghost ? 0.3 : 0.85) * m.alpha;
        if (r.mesh.material.map) r.mesh.material.map.offset.x = -time * 1.2;
        if (r.glow) { r.glow.material.color.set(col); r.glow.material.opacity = (m.ghost ? 0.05 : 0.16) * m.alpha; }
        const s = msgSphere(mi++);
        s.visible = m.alpha > 0.01;
        s.position.copy(r.curve.getPoint(Math.max(0, Math.min(1, m.t))));
        // a response: the sphere in the run's colour (the answer coming back), a request or a message: light
        s.material.color.set(m.status === 'dropped' ? 0xd88a94 : m.rr === 'response' ? col : 0xa8dcef);
        s.material.opacity = m.alpha;
        s.userData.halo.material.color.set(col);
        s.userData.halo.material.opacity = 0.18 * m.alpha;
        const ms = Math.max(0.35, m.s || 1);
        s.scale.setScalar(ms * (m.status === 'inflight' ? 1 + 0.15 * Math.sin(time * 8) : 1));
        const div = labels['M:' + m.id] || label('M:' + m.id, 'msg');
        div.textContent = (m.status === 'dropped' ? '✕ ' : '') + (m.rr === 'response' ? '↩ ' : '') + m.label;
        div.className = 'lbl msg ' + m.status;
        div.style.opacity = m.alpha;
        place(div, s.position.clone().add(new T.Vector3(0, 0.25 * ms, 0)), m.alpha > 0.05, ms);
      }
      for (let i = mi; i < msgPool.length; i++) msgPool[i].visible = false;
      for (const [k, r] of Object.entries(routes)) if (!r.seen) { r.mesh.material.opacity = 0; if (r.glow) r.glow.material.opacity = 0; if (labels[k]) labels[k].style.display = 'none'; }
      // flashes
      let fi = 0;
      for (const f of fr.flashes) {
        if (f.amount <= 0.01 || !pos[f.id]) continue;
        const ring = flashRing(fi++);
        ring.visible = true;
        ring.position.set(pos[f.id].x, 0.03, pos[f.id].z);
        ring.scale.setScalar((0.8 + 1.6 * (1 - f.amount)) * (f.s || 1));
        ring.material.color.set(f.kind === 'complete' ? TONE.good : f.kind === 'clock' || f.kind === 'pause' || f.kind === 'restart' ? TONE.warn : TONE.bad);
        ring.material.opacity = f.amount * 0.6;
        // never a hairline on screen (a flash on a small nested block)
        const ppu = 1 / Math.max(0.1, camera.position.distanceTo(ring.position)) / Math.tan((camera.fov * Math.PI) / 360) * (renderer.domElement.clientHeight / 2);
        const outerPx = 0.95 * ring.scale.x * ppu;
        const fr0 = Math.min(0.6, Math.max(0.15 / 0.95, RING_MIN_PX / Math.max(1, outerPx)));
        const bk = Math.round(fr0 * 50);
        if (ring.userData.b !== bk) { ring.userData.b = bk; ring.geometry.dispose(); ring.geometry = new T.RingGeometry(0.95 * (1 - bk / 50), 0.95, 64); }
      }
      for (let i = fi; i < flashPool.length; i++) flashPool[i].visible = false;

      // the automatic camera follows the step's frame (fr.view moves smoothly between steps) until the user takes over
      if (hbOpt && !hbG) hbG = buildHB();
      const hbOn = !!(hbOpt && hbG);
      const c0 = camFor(null);
      if (hbOn) {
        // the graph up: the whole board and the threads, from lower and more to the side
        c0.target.y += (hbG.height + hbG.top) * 0.47;
        c0.dist = Math.max(c0.dist * 1.15, (hbG.height + hbG.top) * 3.1);
      }
      fitDist = c0.dist; // labels are sized against the distance of the whole-scene view
      if (!userMoved || camAnim) {
        // where the automatic camera stands now
        let pos, tg;
        if (hbOn) { tg = c0.target; pos = tg.clone().addScaledVector(HB_DIR, c0.dist); }
        else {
          const whole = !fr.view || (fr.view.w >= L.bounds.w - 1e-6 && fr.view.h >= L.bounds.h - 1e-6);
          const c = whole ? c0 : camFor(fr.view);
          tg = c.target; pos = tg.clone().addScaledVector(VIEW_DIR, c.dist);
        }
        if (camAnim) {
          const k = Math.min(1, (performance.now() - camAnim.t0) / RESET_MS), e = 1 - Math.pow(1 - k, 3);
          pos = camAnim.pos.clone().lerp(pos, e); tg = camAnim.target.clone().lerp(tg, e);
          if (k >= 1) { camAnim = null; userMoved = false; }
        }
        camera.position.copy(pos);
        controls.target.copy(tg);
      }
      // the camera may go down to the board's own level (eye level with it), never under it: with the target
      // raised (the happens-before graph is up) that is a little past the horizontal
      const tgt = controls.target, dist = Math.max(0.1, camera.position.distanceTo(tgt));
      controls.maxPolarAngle = Math.PI / 2 + Math.asin(Math.max(0, Math.min(0.95, (tgt.y - CAM_MIN_Y) / dist)));
      controls.update();
      if (camera.position.y < CAM_MIN_Y) camera.position.y = CAM_MIN_Y;
      camera.updateMatrixWorld();
      updateHB(fr);
      controls.update();
      composer.render();
    }

    function resize() {
      const w = container.clientWidth, h = container.clientHeight;
      viewK = Math.max(0.6, Math.min(1, Math.min(w / 1000, h / 560)));
      renderer.setSize(w, h, false);
      renderer.domElement.style.width = w + 'px'; renderer.domElement.style.height = h + 'px';
      composer.setSize(w, h);
      bloom.setSize(w, h);
      camera.aspect = w / Math.max(1, h); camera.updateProjectionMatrix(); if (!userMoved) fitCamera();
      if (onChange) onChange();
    }

    function setVisible(v) { renderer.domElement.style.display = v ? '' : 'none'; overlay.style.display = v ? '' : 'none'; }

    return { setModel, setHB, setBackground, render, resize, pick, hover, glint, onChange: (f) => { onChange = f; }, busy: () => !!camAnim || glints.length > 0, isMoved: () => userMoved && !camAnim, lodOf: () => Object.fromEntries(Object.entries(objs).map(([k, g]) => [k, g.userData.lod || 'top'])), setVisible, setLabelScale, resetView, getLabelScale: () => labelMul, renderer, camera, controls };
  }

  (root.ExecViz = root.ExecViz || {}).render3d = { create, available: () => !!(T && (() => { try { const c = document.createElement('canvas'); return !!(c.getContext('webgl2') || c.getContext('webgl')); } catch (e) { return false; } })()) };
})(typeof self !== 'undefined' ? self : this);
