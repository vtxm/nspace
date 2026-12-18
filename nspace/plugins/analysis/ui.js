// Execution Graph: a view of the analysis plugin. From the method at the cursor (Ctrl+Alt+G), what runs next -
// calls, async tasks, future continuations, messages to their handlers - drawn as a graph over the code: a click
// on a node opens the method, on an edge the place where it happens; double click re-roots the graph there.
// The agent drives it too: ide_command('exec.graph.show', {graph | start}), ('exec.graph.focus', {node}).
import { GraphView, KIND } from './graphview.js';

export function activate(ide) {
  const st = { g: null, history: [], depth: ide.storage.get('depth', 3), hidden: ide.storage.get('hidden', []),
               view: null, el: null, busy: false, handle: null };
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = ide.asset('graph.css');
  document.head.appendChild(css);
  ide.onDispose(() => css.remove());

  const project = () => ide.project()?.root;
  const rel = (p) => p;   // anchors are repository-relative already
  const label = (g) => g ? (g.nodes.find((n) => n.id === g.root)?.label || '') : '';

  // ------------------------------------------------------------------------------------------- the view
  ide.views.register('exec.graph', {
    title: 'Execution Graph', area: 'bottom', description: 'execution graph: calls, async, continuations, messages',
    create(el, view) {
      st.el = el; st.handle = view;
      el.classList.add('xg');
      el.innerHTML = `
        <div class="xg-bar">
          <button class="tb" data-a="back" title="Back (previous graph)">◀</button>
          <span class="xg-title">No graph yet: Ctrl+Alt+G on a method</span>
          <span class="grow"></span>
          <span class="xg-kinds">${Object.entries(KIND).map(([k, v]) => `<label class="xg-kind" style="--c:${v.color}"><input type="checkbox" data-k="${k}">${v.title}</label>`).join('')}</span>
          <span class="mut">depth</span><button class="tb" data-a="less">−</button><span class="xg-depth"></span><button class="tb" data-a="more">+</button>
          <button class="tb" data-a="dir" title="What it leads to / what leads to it">→</button>
          <button class="tb" data-a="fit" title="Fit">⤢</button>
          <button class="tb" data-a="ask" title="Ask the agent about this graph">Ask</button>
          <button class="tb" data-a="menu" title="More">⋯</button>
        </div>
        <div class="xg-canvas"></div>
        <div class="xg-foot mut"></div>`;
      st.view = new GraphView(el.querySelector('.xg-canvas'), {
        onNode: (n) => openNode(n),
        onEdge: (e) => openEdge(e),
        onNodeDbl: (n) => graphFrom({ method: n.id }, st.g?.direction),
        onNodeMenu: (n, ev) => ide.ui.menu([
          { title: 'Graph from here', run: () => graphFrom({ method: n.id }, 'out') },
          { title: 'What leads here', run: () => graphFrom({ method: n.id }, 'in') },
          { title: 'Paths from the root to here', run: () => paths(st.g.root, n.id) },
          { title: 'Open in editor', run: () => openNode(n) },
          { title: 'Ask the agent about this method', run: () => ask(n) },
        ], { x: ev.clientX, y: ev.clientY }),
      });
      st.view.setHidden(st.hidden);
      for (const c of el.querySelectorAll('.xg-kind input')) {
        c.checked = !st.hidden.includes(c.dataset.k);
        c.onchange = () => {
          st.hidden = [...el.querySelectorAll('.xg-kind input')].filter((x) => !x.checked).map((x) => x.dataset.k);
          ide.storage.set('hidden', st.hidden);
          st.view.setHidden(st.hidden);
        };
      }
      el.querySelector('.xg-bar').onclick = (e) => {
        const a = e.target.closest('[data-a]')?.dataset.a;
        if (!a) return;
        if (a === 'back') back();
        if (a === 'less' || a === 'more') { st.depth = Math.max(1, Math.min(8, st.depth + (a === 'more' ? 1 : -1))); ide.storage.set('depth', st.depth); drawBar(); if (st.g) graphFrom({ method: st.g.root }, st.g.direction, true); }
        if (a === 'dir' && st.g) graphFrom({ method: st.g.root }, st.g.direction === 'in' ? 'out' : 'in');
        if (a === 'fit') st.view.fit();
        if (a === 'ask') ask();
        if (a === 'menu') ide.ui.menu([
          { title: 'Rebuild facts (after a build of the project)', run: () => ide.commands.run('exec.build') },
          { title: 'Edit semantics rules', run: () => ide.commands.run('exec.rules') },
          { title: 'Graph of a method…', run: () => ide.commands.run('exec.find') },
        ], e.target);
      };
      drawBar();
      if (st.g) paint();
      return { dispose() { st.view?.dispose(); st.view = null; st.el = null; st.handle = null; }, shown() { if (st.g) requestAnimationFrame(() => st.view?.fit()); } };
    },
  });

  function drawBar() {
    if (!st.el) return;
    st.el.querySelector('.xg-depth').textContent = st.depth;
    st.el.querySelector('[data-a=dir]').textContent = st.g?.direction === 'in' ? '←' : '→';
    st.el.querySelector('[data-a=back]').disabled = !st.history.length;
  }

  function draw(g, title) {
    st.g = g;
    st.title = title;
    const had = !!st.view;
    ide.views.show('exec.graph', { focus: false });   // a new view paints in create()
    if (had) paint();
  }

  function paint() {
    const g = st.g, title = st.title;
    if (!st.view || !g) return;
    st.view.render(g);
    const what = g.found === false ? 'no path found' : `${g.nodes.length} methods · ${g.edges.length} edges${g.truncated ? ' · truncated (depth or size)' : ''}`;
    st.el.querySelector('.xg-title').textContent = title || `${g.direction === 'in' ? 'What leads to' : 'From'} ${label(g)}${g.found ? ` → ${g.nodes.find((n) => n.id === g.target)?.label}` : ''}`;
    st.el.querySelector('.xg-foot').textContent = `${what} · click: code · double click: graph from there · right click: more`;
    st.handle?.setTitle(`Execution Graph: ${label(g)}`);
    drawBar();
    requestAnimationFrame(() => { st.view?.fit(); markCursor(); });
  }

  function push(g, title) { if (st.g) st.history.push(st.g); if (st.history.length > 30) st.history.shift(); draw(g, title); }
  function back() { const g = st.history.pop(); if (g) draw(g); }

  async function run(fn) {
    if (st.busy) return null;
    st.busy = true;
    ide.ui.status('Execution graph…', true);
    try { return await fn(); } catch (e) {
      ide.ui.status('');
      if (/no facts|exec_build|no compiled/.test(e.message)) {
        if (await ide.ui.confirm(`${e.message}\n\nRead the compiled classes now?`, 'Build facts', 'Cancel')) { await build(); return fn(); }
        return null;
      }
      ide.ui.toast(e.message);
      return null;
    } finally { st.busy = false; ide.ui.status(''); }
  }

  async function graphFrom(start, direction = 'out', replace = false) {
    const g = await run(() => ide.backend.call('graph', { root: project(), start, depth: st.depth, direction }));
    if (g) (replace ? draw(g) : push(g));
    return g;
  }

  async function paths(from, to) {
    const g = await run(() => ide.backend.call('paths', { root: project(), from: { method: from }, to: { method: to } }));
    if (g) push(g);
    return g;
  }

  async function build() {
    ide.ui.status('Reading the compiled classes…', true);
    const r = await ide.backend.call('build', { root: project() });
    const errs = Object.entries(r.errors || {});
    ide.ui.status(errs.length ? `Facts: ${errs.map(([k, v]) => `${k}: ${v}`).join('; ')}` : r.note || `Facts ready in ${r.seconds} s`);
    return r;
  }

  async function openNode(n) {
    if (!n.path) return ide.ui.status(`${n.label}: no source in this project`);
    await ide.editor.open(n.path, { line: n.line || 1 });
    ide.editor.clear('exec');
    if (n.line) ide.editor.highlight('exec', { line: n.line, end_line: n.end_line || n.line }, n.label, 'info');
  }

  async function openEdge(e) {
    if (!e.path) return;
    await ide.editor.open(e.path, { line: e.line });
    ide.editor.clear('exec');
    const k = KIND[e.kind]?.title || e.kind;
    ide.editor.highlight('exec', { line: e.line, end_line: e.line }, `${k}${e.label ? `: ${e.label}` : ''}${e.rule ? ` [${e.rule}]` : ''}`, 'focus');
  }

  async function ask(n) {
    if (!st.g) return ide.ui.toast('No graph yet');
    const q = await ide.ui.input(n ? `Ask the agent about ${n.label}` : 'Ask the agent about this graph', '', 'e.g. why does X wait for Y?');
    if (!q) return;
    const text = await ide.backend.call('explain', { graph: st.g });
    await ide.agent.send(`${q}\n\nExecution graph of ${project()} (nspace exec_graph; n = node, edges with code anchors${n ? `; about node ${st.g.nodes.findIndex((x) => x.id === n.id)} ${n.label}` : ''}):\n${JSON.stringify(text)}`,
      { kind: 'exec-graph' });
    ide.ui.status('Sent to the agent');
  }

  // which nodes contain the cursor
  function markCursor(c = ide.editor.active()) {
    if (!st.view || !st.g || !c?.file) return;
    const f = c.file.replace(/\\/g, '/').toLowerCase();
    const ids = new Set(st.g.nodes.filter((n) => n.path && f.endsWith(n.path.toLowerCase()) && n.line && c.line >= n.line && c.line <= (n.end_line || n.line)).map((n) => n.id));
    st.view.mark(ids);
  }
  ide.events.on('cursor', (c) => markCursor({ file: c.path, line: c.line }));
  // every project keeps its own graph (and its back history): switching the project shows that project's
  const byRoot = new Map();
  st.root = project();
  ide.events.on('project', () => {
    const k = project();
    if (k === st.root) return;
    byRoot.set(st.root, { g: st.g, title: st.title, history: st.history });
    st.root = k;
    Object.assign(st, byRoot.get(k) || { g: null, title: '', history: [] });
    if (!st.el) return;
    if (st.g) paint();
    else {
      try { st.view?.render({ nodes: [], edges: [], root: null }); } catch (e) { /* an empty canvas */ }
      st.el.querySelector('.xg-title').textContent = 'No graph yet: Ctrl+Alt+G on a method';
      st.el.querySelector('.xg-foot').textContent = '';
    }
    drawBar();
  });
  ide.backend.on('built', (r) => ide.ui.status(r.errors && Object.keys(r.errors).length ? `Facts: ${JSON.stringify(r.errors)}` : `Execution facts rebuilt (${r.seconds} s)`));
  ide.backend.on('progress', (p) => ide.ui.status(p.message, true));
  ide.backend.on('semantics', () => { if (st.g) graphFrom({ method: st.g.root }, st.g.direction, true); });

  // ------------------------------------------------------------------------------------------- commands
  const here = () => {
    const c = ide.editor.active();
    if (!c?.file) throw new Error('Put the cursor in a method');
    return { file: c.file, line: c.line };
  };
  ide.commands.register({ id: 'exec.graph.here', title: 'Execution Graph from Here', keys: ['Ctrl+Alt+G'], menu: 'Analysis',
    description: 'what runs after the method at the cursor', run: () => graphFrom(here(), 'out') });
  ide.commands.register({ id: 'exec.graph.callers', title: 'Execution Graph: What Leads Here', keys: ['Ctrl+Alt+Shift+G'], menu: 'Analysis',
    description: 'what leads to the method at the cursor', run: () => graphFrom(here(), 'in') });
  ide.commands.register({ id: 'exec.find', title: 'Execution Graph of Method…', menu: 'Analysis', async run() {
    const m = await ide.ui.pick({ title: 'Method', placeholder: 'Class.method', items: async (q) => (q.length < 2 ? [] : (await ide.backend.call('find', { root: project(), query: q })).map((x) => ({ ...x, title: x.label, detail: x.path || '' }))) });
    if (m) return graphFrom({ method: m.id }, 'out');
  } });
  ide.commands.register({ id: 'exec.paths', title: 'Execution Paths from Here to…', menu: 'Analysis', async run(args = {}) {
    if (args.from && args.to) return paths(args.from, args.to);
    const from = await run(() => ide.backend.call('graph', { root: project(), start: here(), depth: 1 }));
    if (!from) return;
    const m = await ide.ui.pick({ title: `Paths from ${label(from)} to`, placeholder: 'Class.method', items: async (q) => (q.length < 2 ? [] : (await ide.backend.call('find', { root: project(), query: q })).map((x) => ({ ...x, title: x.label, detail: x.path || '' }))) });
    if (m) return paths(from.root, m.id);
  } });
  ide.commands.register({ id: 'exec.build', title: 'Rebuild Execution Facts', menu: 'Analysis',
    description: 'read the compiled classes again (after a build)', run: () => run(build) });
  ide.commands.register({ id: 'exec.rules', title: 'Edit Semantics Rules', menu: 'Analysis', async run() {
    const r = await ide.backend.call('semantics_file', { root: project() });
    await ide.editor.open(r.file, { line: 1 });
    ide.ui.status('Rules: async | continuation | complete | send | handler | register — saved changes apply to the next graph');
  } });
  ide.commands.register({ id: 'exec.graph.show', title: 'Execution Graph: Show', description: 'args: {graph} | {start: {method} | {file, line}, depth, direction}; agent', async run(args = {}) {
    if (args.depth) { st.depth = args.depth; ide.storage.set('depth', st.depth); }
    if (args.graph) { push(args.graph, args.title); return { shown: args.graph.nodes.length }; }
    const g = await graphFrom(args.start || here(), args.direction || 'out');
    return g ? { shown: g.nodes.length, root: g.root } : { shown: 0 };
  } });
  ide.commands.register({ id: 'exec.graph.focus', title: 'Execution Graph: Focus Node', description: 'args: {node: id or label, open: true}; agent walkthroughs', async run(args = {}) {
    if (!st.g) throw new Error('no graph shown');
    const n = st.g.nodes.find((x) => x.id === args.node || x.label === args.node) || st.g.nodes[+args.node];
    if (!n) throw new Error(`no node ${args.node}`);
    ide.views.show('exec.graph', { focus: false });
    st.view?.select(n.id); st.view?.center(n.id);
    if (args.open !== false) await openNode(n);
    return { focused: n.label };
  } });
}
