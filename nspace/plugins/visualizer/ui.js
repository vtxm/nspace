// The exec-visualizer player as an IDE view (a system plugin on the same API as any other plugin).
// The player runs in an iframe served by the IDE at /viz/; it talks to the window with postMessage:
// execviz.ready, execviz.code {phase, focus, refs, highlights} -> the code of a step is shown in an editor diff tab.

export function activate(ide) {
  let frame = null, ready = false, pending = [], handle = null, chain = Promise.resolve();

  // what the player is to show: kept until it is ready (a load starts the list again), sent again when it reloads
  const send = (m) => { pending = m.type === 'execviz.load' ? [m] : [...pending, m]; if (ready && frame) frame.contentWindow.postMessage(m, '*'); };

  ide.views.register('visualizer.player', {
    title: 'Visualization', area: 'editor', description: 'exec-visualizer scenario player',
    create(el, view) {
      el.innerHTML = '<iframe title="Visualization"></iframe>';
      frame = el.querySelector('iframe');
      ready = false;
      // the IDE's keys (Ctrl / Alt combinations: voice, Find Action...) while the focus is in the player: the player
      // uses bare keys only, so these go on to the window (the iframe is of the same origin)
      frame.addEventListener('load', () => {
        try {
          frame.contentWindow.addEventListener('keydown', (e) => {
            if (!(e.ctrlKey || e.altKey || e.metaKey) || /^(Control|Alt|Shift|Meta)/.test(e.code)) return;
            const ev = new KeyboardEvent('keydown', { key: e.key, code: e.code, ctrlKey: e.ctrlKey, altKey: e.altKey,
              shiftKey: e.shiftKey, metaKey: e.metaKey, bubbles: true, cancelable: true });
            window.dispatchEvent(ev);
            if (ev.defaultPrevented) e.preventDefault();
          }, true);
        } catch (err) { /* another origin: its keys stay its own */ }
      });
      // the player's files from /viz/, the scenarios and their voice-over from the user's data (/viz/data/: base)
      frame.src = '/viz/index.html?messages=1&keyboard=focus&hash=0&code-panel=external&base=/viz/data/';
      handle = view;
      const last = ide.storage.get('last', null);     // after a restart: the visualization that was open
      if (!pending.length && last) pending = [{ type: 'execviz.load', url: `scenarios/${encodeURIComponent(last)}.json` }];
      if (pending.length && last) view.setTitle(`Visualization: ${last}`);
      return { dispose() { frame = null; ready = false; handle = null; }, focus() { frame?.focus(); } };
    },
  });

  // a pick of the scene in words: "message LeaseGrantedMessage from placement driver to replica (step 2)"
  const describePick = (m) => {
    const at = m.step ? ` (step ${m.step}${m.stepText ? `: ${m.stepText}` : ''})` : '';
    if (m.kind === 'message') return `${m.response ? 'response' : 'message'} ${m.label || m.id} from ${m.fromName} to ${m.toName}${at}`;
    if (m.kind === 'link') return `link ${m.linkType}${m.label ? ` ${m.label}` : ''} from ${m.fromName} to ${m.toName}${at}`;
    return `${m.kind} ${m.name || m.id}${m.entityType ? ` (${m.entityType})` : ''}${m.state ? `, state ${m.state}` : ''}${at}`;
  };
  const onMessage = async (e) => {
    const m = e.data;
    if (!frame || e.source !== frame.contentWindow || !m || typeof m.type !== 'string' || !m.type.startsWith('execviz.')) return;
    if (m.type === 'execviz.ready') { ready = true; for (const x of pending) frame.contentWindow.postMessage(x, '*'); }
    // one after another: a tab's blink must not let the next step's code overtake it
    // a click on the scene while the user speaks: what it hit goes to the agent with their words
    if (m.type === 'execviz.pick') ide.agent.point?.({ clicked: describePick(m), extra: { 'visualizer scene': `scenario ${m.scenario}, ${m.view} view, ${m.kind} id ${m.id}${m.version ? `, run ${m.version}` : ''}` } });
    if (m.type === 'execviz.load' && playWhenLoaded && m.scenario === playWhenLoaded) { playWhenLoaded = null; send({ type: 'execviz.play' }); }
    if (m.type === 'execviz.code' && m.focus) chain = chain.then(() => showCode(m)).catch((err) => console.warn('visualizer: code', err));
    // a scenario from static analysis: each step's places in the project's files (anchors/<ID>.json)
    if (m.type === 'execviz.step' && m.scenario && !m.intro && m.step) {
      chain = chain.then(() => showAnchors(m.scenario, m.step)).catch((err) => console.warn('visualizer: anchors', err));
    }
  };

  // ---- the code of a change in the editor: a diff tab per file (before | after, as the scenario's source resolved it:
  // scenarios/<ID>.src.js), the step's lines lit, the call a transition goes through blinking, the tab of the file the
  // code goes on in blinking before the view switches to it. The player's own code panel is off (code-panel=external).
  const sources = new Map();          // scenario id -> its source {files: [{path, before, after, status}], base, head, mode}
  const sourceOf = async (id) => {
    if (!sources.has(id)) {
      sources.set(id, fetch(`/viz/data/scenarios/${encodeURIComponent(id)}.src.js`, { cache: 'no-cache' })
        .then((r) => (r.ok ? r.text() : null))
        .then((t) => { if (!t) return null; const i = t.indexOf('] = '); return JSON.parse(t.slice(i + 4).trim().replace(/;$/, '')); })
        .catch(() => null));
    }
    return sources.get(id);
  };
  const anchorsOf = new Map();       // scenario id -> its anchors or null (not a static scenario)
  let lastAnchor = null;
  async function showAnchors(id, step) {
    if (!anchorsOf.has(id)) {
      anchorsOf.set(id, await fetch(`/viz/data/anchors/${encodeURIComponent(id)}.json`, { cache: 'no-cache' })
        .then((r) => (r.ok ? r.json() : null)).catch(() => null));
    }
    const a = anchorsOf.get(id);
    const at = a?.steps?.[String(step)];
    if (!at || !at.length) return;
    const key = `${id}:${step}`;
    if (key === lastAnchor) return;
    lastAnchor = key;
    ide.editor.clear('viz-static');
    ide.editor.clear('viz-static-m');
    const first = at[0];
    const full = (f) => (a.root && !/^[A-Za-z]:|^\//.test(f) ? `${a.root.replace(/[\\/]$/, '')}/${f}` : f);
    const path = full(first.file);
    // as the player's own code panel does: within the open file the view slides to the step (350 ms), the method
    // around it is lit, the step's line stands out with its method's name
    await ide.editor.open(path, { line: first.line, highlight: 'viz-static', smooth: 350, method: 'viz-static-m',
      message: `${first.method}${first.context ? ` (${first.context})` : ''}` });
    for (const x of at.slice(1)) if (full(x.file) === path) ide.editor.highlight('viz-static', { path, line: x.line }, x.method, 'focus');
  }
  let shown = null;                   // the diff tab key the code is in now
  const label = (src) => {
    const short = (x) => (/^[0-9a-f]{12,}$/.test(x) ? x.slice(0, 8) : x);
    return { worktree: 'HEAD ↔ working tree', staged: 'HEAD ↔ staged', commit: `${short(src.head)}^ ↔ ${short(src.head)}`,
      branches: `${short(src.base)} … ${short(src.head)}`, patch: `${short(src.base || 'HEAD')} + patch` }[src.mode]
      || (src.base || src.head ? `${short(src.base || 'base')} ↔ ${short(src.head || 'head')}` : src.pr ? `PR ${src.pr}` : 'before ↔ after');
  };
  async function showCode(m) {
    const src = await sourceOf(m.scenario);
    const f = src?.files.find((x) => x.path === m.focus.file);
    if (!f) return;
    const key = `viz:${m.scenario}:${f.path}`;
    const opened = ide.editor.hasDiff(key);
    if (m.phase === 'transition-go' && shown && shown !== key) {      // the code goes on in another file: its tab blinks first
      if (!opened) await ide.editor.diff({ key, path: f.path, title: `${f.path}: ${label(src)}`, left: f.before, right: f.after });
      ide.editor.blinkTab(key, 700);
      await new Promise((r) => setTimeout(r, 700));
    }
    await ide.editor.diff({ key, path: f.path, title: `${f.path}: ${label(src)}`, left: f.before, right: f.after });
    shown = key;
    ide.editor.diffUnmark(null, 'viz');
    ide.editor.diffUnmark(null, 'viz-call');
    for (const r of (m.refs || []).filter((x) => x.file === f.path)) {
      ide.editor.diffMark(key, r.side, 'viz', { line: r.lines[0], end_line: r.lines[1] }, 'info');
    }
    for (const h of (m.highlights || []).filter((x) => x.file === f.path)) {
      const range = h.start != null ? { line: h.line, col: h.start + 1, end_col: h.end + 1 } : { line: h.line };
      ide.editor.diffMark(key, h.side, 'viz-call', range, h.start != null ? 'call' : 'focus');
    }
    ide.editor.diffShow(key, m.focus.side, m.focus.line);
  };
  window.addEventListener('message', onMessage);
  ide.onDispose(() => window.removeEventListener('message', onMessage));

  let playWhenLoaded = null;          // the scenario to play as soon as the player has it (viz_add / viz_open play)
  const open = (id, { step = null, alternative = null, play = false } = {}) => {
    playWhenLoaded = play ? id : null;
    sources.delete(id);             // a scenario written again: its code too
    anchorsOf.delete(id);
    lastAnchor = null;
    send({ type: 'execviz.load', url: `scenarios/${encodeURIComponent(id)}.json` });
    if (alternative) send({ type: 'execviz.setAlternative', alternative });   // a bug's fix: the correct run
    if (step) send({ type: 'execviz.seek', step });
    // under the code it walks through: the editor's bottom panel (once; a later move by the user stays)
    const placed = ide.storage.get('placed-editor', false);
    ide.views.show('visualizer.player', placed ? {} : { area: 'editor' });
    if (!placed) ide.storage.set('placed-editor', true);
    ide.storage.set('last', id);
    handle?.setTitle(`Visualization: ${id}`);
  };

  ide.commands.register({
    id: 'viz', title: 'Show Visualization', keys: ['Ctrl+Shift+V'],
    description: 'Choose an exec-visualizer scenario and play it; args: {id}',
    async run(args = {}) {
      if (args.id) return open(args.id);
      const r = await ide.backend.call('scenarios');
      if (!r.configured) return ide.ui.toast(`exec-visualizer is not configured ([plugins.visualizer] viewer; now ${r.viewer})`);
      const s = await ide.ui.pick({
        title: 'Visualization', items: r.scenarios.map((x) => ({ ...x, title: x.id, detail: `${x.title || ''} · ${x.kind || ''}` })),
      });
      if (s) open(s.id);
      return s ? { opened: s.id } : { opened: null };
    },
  });

  ide.backend.on('open', (d) => d?.id && open(d.id, d));
}
