// The exec-visualizer player as an IDE view (a system plugin on the same API as any other plugin).
// The player runs in an iframe served by the IDE at /viz/; it talks to the window with postMessage:
// execviz.ready, execviz.code {focus: {file, line}, refs} -> the code of a step is shown in the editor.

export function activate(ide) {
  let frame = null, ready = false, pending = null, handle = null;

  const send = (m) => { pending = m; if (ready && frame) frame.contentWindow.postMessage(m, '*'); };

  ide.views.register('visualizer.player', {
    title: 'Visualization', area: 'right', description: 'exec-visualizer scenario player',
    create(el, view) {
      el.innerHTML = '<iframe title="Visualization"></iframe>';
      frame = el.querySelector('iframe');
      ready = false;
      frame.src = '/viz/index.html?messages=1&keyboard=focus&hash=0&code-panel=external';
      handle = view;
      if (pending?.id) view.setTitle(`Visualization: ${pending.id}`);
      return { dispose() { frame = null; ready = false; handle = null; }, focus() { frame?.focus(); } };
    },
  });

  const onMessage = async (e) => {
    const m = e.data;
    if (!frame || e.source !== frame.contentWindow || !m || typeof m.type !== 'string' || !m.type.startsWith('execviz.')) return;
    if (m.type === 'execviz.ready') { ready = true; if (pending) frame.contentWindow.postMessage(pending, '*'); }
    if (m.type === 'execviz.code' && m.focus && ide.project()) {
      // the step points at code: show it in the editor (paths are repository-relative)
      try {
        await ide.editor.open(m.focus.file, { line: m.focus.line });
        ide.editor.clear('viz');
        for (const r of (m.refs || []).filter((x) => x.file === m.focus.file)) {
          ide.editor.highlight('viz', { line: r.lines[0], end_line: r.lines[1] }, '', 'info');
        }
      } catch (err) { /* the file is not in this project */ }
    }
  };
  window.addEventListener('message', onMessage);
  ide.onDispose(() => window.removeEventListener('message', onMessage));

  const open = (id) => {
    send({ type: 'execviz.load', id });
    ide.views.show('visualizer.player');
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

  ide.backend.on('open', (d) => d?.id && open(d.id));
}
