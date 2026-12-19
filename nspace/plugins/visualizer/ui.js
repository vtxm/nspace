// The exec-visualizer player as an IDE view (a system plugin on the same API as any other plugin).
// The player runs in an iframe served by the IDE at /viz/; it talks to the window with postMessage:
// execviz.ready, execviz.code {phase, focus, refs, highlights} -> the code of a step is shown in an editor diff tab.

export function activate(ide) {
  let frame = null, ready = false, pending = [], handle = null, chain = Promise.resolve();
  let vstate = null;                  // the player now: {scenario, title, playing, step, steps, t, total, ended}

  // what the player is to show: kept until it is ready (a load starts the list again), sent again when it reloads
  // (a hidden view is out of the page: its iframe has no window until it is shown again, then it reloads and says
  // ready, and gets the list; a send to it then only keeps the message - it threw, and the view was never shown)
  const send = (m) => { pending = m.type === 'execviz.load' ? [m] : [...pending, m]; if (ready && frame?.contentWindow) frame.contentWindow.postMessage(m, '*'); };

  ide.views.register('visualizer.player', {
    // not restored at the start (transient): it opens when a scenario is shown (the last one gave "Scenario is not
    // valid" on every restart)
    title: 'Visualization', area: 'editor', transient: true, description: 'exec-visualizer scenario player',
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
      const last = ide.storage.get('last', null);
      if (pending.length && last) view.setTitle(`Visualization: ${last}`);
      return { dispose() { frame = null; ready = false; handle = null; vstate = null; ide.events.emit('state', null); }, focus() { frame?.focus(); },
        hidden() { ready = false; if (vstate) { vstate = null; ide.events.emit('state', null); } } };
    },
  });

  // a pick of the scene in words: "message LeaseGrantedMessage from placement driver to replica (step 2)"
  const describePick = (m) => {
    const at = m.step ? ` (step ${m.step}${m.stepText ? `: ${m.stepText}` : ''})` : '';
    if (m.kind === 'message') return `${m.response ? 'response' : 'message'} ${m.label || m.id} from ${m.fromName} to ${m.toName}${at}`;
    if (m.kind === 'link') return `link ${m.linkType}${m.label ? ` ${m.label}` : ''} from ${m.fromName} to ${m.toName}${at}`;
    return `${m.frame ? 'the space inside the frame of ' : ''}${m.kind} ${m.name || m.id}${m.entityType ? ` (${m.entityType})` : ''}${m.state ? `, state ${m.state}` : ''}${at}`;
  };
  const onMessage = async (e) => {
    const m = e.data;
    if (!frame || e.source !== frame.contentWindow || !m || typeof m.type !== 'string' || !m.type.startsWith('execviz.')) return;
    if (m.type === 'execviz.ready') { ready = true; for (const x of pending) frame.contentWindow?.postMessage(x, '*'); }
    // one after another: a tab's blink must not let the next step's code overtake it
    // a click on the scene while the user speaks: what it hit goes to the agent with their words
    if (m.type === 'execviz.pick') ide.agent.point?.({ clicked: describePick(m), extra: { 'visualizer scene': `scenario ${m.scenario}, ${m.view} view, ${m.kind} id ${m.id}${m.version ? `, run ${m.version}` : ''}` } });
    if (m.type === 'execviz.load' && playWhenLoaded && m.scenario === playWhenLoaded) { playWhenLoaded = null; send({ type: 'execviz.play' }); }
    // one voice at a time: the visualization plays, the agent stops speaking
    if (m.type === 'execviz.play') ide.backend.tool('speech_stop', {}).catch(() => {});
    // what the player is doing, for the agent's chat (its progress line): playing, the step, the time, what is left
    if (['execviz.load', 'execviz.time', 'execviz.play', 'execviz.pause', 'execviz.ended', 'execviz.error'].includes(m.type)) {
      const k = m.type.slice(8);
      if (k === 'load') vstate = { scenario: m.scenario, title: m.title, steps: m.steps, t: 0, total: 0, playing: false };
      else if (k === 'error') vstate = null;
      else if (vstate) {
        if (k === 'time') Object.assign(vstate, { t: m.t, total: m.total, step: m.step, playing: m.playing });
        else vstate.playing = k === 'play';
        if (k === 'ended') vstate.ended = true; else if (k === 'play') vstate.ended = false;
      }
      ide.events.emit('state', vstate && { ...vstate, at: Date.now() });
    }
    // a diff's code: its diff tabs; any other scenario tied to code: the project's files in editor tabs
    if (m.type === 'execviz.code' && m.diff === false) { codeSeen.add(m.scenario); walkFiles(m); }
    else if (m.type === 'execviz.code' && m.focus) chain = chain.then(() => showCode(m)).catch((err) => console.warn('visualizer: code', err));
    // an older static scenario (no code on its steps): each step's places from anchors/<ID>.json
    if (m.type === 'execviz.step' && m.scenario && !m.intro && m.step) {
      chain = chain.then(() => new Promise((r) => setTimeout(r, 30)))
        .then(() => (codeSeen.has(m.scenario) ? null : showAnchors(m.scenario, m.step))).catch((err) => console.warn('visualizer: anchors', err));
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
  // ---- the code of any scenario tied to code, in the project's own files, walked as the player's code panel walks
  // it (diffview.transition). A transition happens on the code the user is looking at: the call that leads on is lit
  // (800 ms) only if it is on screen - the view never jumps to it. Then in another file a frame shrinks onto that
  // file's tab (500 ms), the tab blinks (350 ms), and the editor goes there; in the same file the view slides
  // (350 ms). No call on screen: the code moves on at once (the slide, or the tab). The step's lines are lit, the
  // method around them faintly; "select" is selected as a hand would. 'transition-go' comes when the panel would
  // switch.
  const codeSeen = new Set();
  let fileShown = null, walkT = [];
  const abs = (m, f) => (!f || /^([A-Za-z]:)?[\\/]/.test(f) || !m.source?.root ? f : `${m.source.root.replace(/[\\/]$/, '')}/${f}`);
  const sameFile = (a, b) => !!a && !!b && a.replace(/\\/g, '/').toLowerCase() === b.replace(/\\/g, '/').toLowerCase();
  const later = (ms, f) => walkT.push(setTimeout(f, ms));
  async function lightStep(m, path, smooth) {
    const refs = (m.refs || []).filter((r) => sameFile(abs(m, r.file), path));
    const first = refs[0] ? refs[0].lines[0] : m.focus?.line || 1;
    ide.editor.clear('viz-hit'); ide.editor.clear('viz-m'); ide.editor.clear('viz-call');
    await ide.editor.open(path, { line: first, smooth: smooth ? 350 : 0, method: 'viz-m', methodKind: 'method' });
    fileShown = path;
    for (const r of refs) ide.editor.highlight('viz-hit', { path, line: r.lines[0], end_line: r.lines[1] }, '', 'hit');
    const sel = m.select;
    if (sel && sameFile(abs(m, sel.file), path)) ide.editor.selectText?.(path, { line: sel.line, text: sel.text || undefined, end_line: sel.end_line || undefined }, 350);
  }
  function walkFiles(m) {
    if (m.phase === 'transition-blink') {
      walkT.forEach(clearTimeout); walkT = [];
      const h = (m.highlights || [])[0], at = h && abs(m, h.file);
      const lit = !!h && sameFile(at, fileShown) && !!ide.editor.blinkCall?.('viz-call', at, h.line, h.text);
      const to = m.next && m.next[0] && abs(m, m.next[0].file);
      if (to && fileShown && sameFile(to, fileShown) && !lit) {
        // nothing to show on this screen: the view slides to the next step now, not after a pause
        const line = m.next[0].lines[0];
        later(0, () => ide.editor.open(to, { line, smooth: 350 }));
      }
      if (to && fileShown && !sameFile(to, fileShown)) {       // another file: the eye goes to its tab first
        later(lit ? 800 : 0, async () => {
          const key = await ide.editor.openBackground?.(to);
          if (!key) return;
          ide.editor.ringTab?.(key, 500);
          later(500, () => ide.editor.blinkTab(key, 350));
        });
      }
      return;
    }
    const target = m.refs && m.refs[0] ? abs(m, m.refs[0].file) : m.focus && abs(m, m.focus.file);
    if (!target) return;
    const smooth = m.phase === 'transition-go' && sameFile(target, fileShown);
    chain = chain.then(() => lightStep(m, target, smooth)).catch((err) => console.warn('visualizer: code', err));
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
    if (m.phase === 'transition-blink') {
      // the call that leads on, lit where the user looks: only on the tab in front and on screen; never a scroll to it
      ide.editor.diffUnmark(null, 'viz-call');
      for (const h of (m.highlights || []).filter((x) => x.file === f.path)) {
        if (!(shown === key && ide.editor.diffVisible?.(key, h.side, h.line))) continue;
        const range = h.start != null ? { line: h.line, col: h.start + 1, end_col: h.end + 1 } : { line: h.line };
        ide.editor.diffMark(key, h.side, 'viz-call', range, h.start != null ? 'call' : 'focus');
      }
      return;
    }
    if (m.phase === 'transition-go' && shown && shown !== key) {      // the code goes on in another file: its tab blinks first
      if (!opened) await ide.editor.diff({ key, path: f.path, title: `${f.path}: ${label(src)}`, left: f.before, right: f.after });
      ide.editor.blinkTab(key, 700);
      await new Promise((r) => setTimeout(r, 700));
    }
    const slideOn = m.phase === 'transition-go' && shown === key;     // the same file: the view slides on
    await ide.editor.diff({ key, path: f.path, title: `${f.path}: ${label(src)}`, left: f.before, right: f.after });
    shown = key;
    ide.editor.diffUnmark(null, 'viz');
    ide.editor.diffUnmark(null, 'viz-call');
    for (const r of (m.refs || []).filter((x) => x.file === f.path)) {
      ide.editor.diffMark(key, r.side, 'viz', { line: r.lines[0], end_line: r.lines[1] }, 'info');
    }
    // (the call of the transition that led here was lit on the previous screen: not again on this one)
    ide.editor.diffShow(key, m.focus.side, m.focus.line, slideOn ? 350 : 0);
  };
  window.addEventListener('message', onMessage);
  ide.onDispose(() => window.removeEventListener('message', onMessage));
  // one voice at a time: the agent starts speaking, the visualization pauses (its voice-over with it)
  ide.events.on('speech', (sp) => {
    if (sp?.state === 'speaking' && ready && frame?.contentWindow) frame.contentWindow.postMessage({ type: 'execviz.pause' }, '*');
  });
  // an agent's walk points at parts of the scene: rings around them (a step of the scenario first, if it names one)
  ide.events.on('viz.point', (p) => { if (p) send({ type: 'execviz.point', ids: p.ids || [], step: p.step }); });

  let playWhenLoaded = null;          // the scenario to play as soon as the player has it (viz_add / viz_open play)
  const open = (id, { step = null, alternative = null, play = false } = {}) => {
    playWhenLoaded = play ? id : null;
    sources.delete(id);             // a scenario written again: its code too
    anchorsOf.delete(id);
    codeSeen.delete(id);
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
