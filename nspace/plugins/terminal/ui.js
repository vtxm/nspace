// Terminal: a panel with a command line. Enter runs the command in the panel's folder (the project's at first; `cd`
// carries over), the output streams in; Ctrl+C stops the running command, ↑/↓ walk the history, Ctrl+L clears.
// Several lines (pasted, or Shift+Enter) run as one script; the field grows with them.
// Every project has its own session (output, folder, running command); the panel shows the active project's.
// Ctrl+Q, T opens it (it is not in the switcher).
export function activate(ide) {
  const st = { history: ide.storage.get('history', []), hi: -1, el: null, input: null, prompt: null,
               sessions: new Map() };       // project root -> {out: <pre>, cwd, running}
  const css = document.createElement('style');
  css.textContent = `
    .term { display: flex; flex-direction: column; height: 100%; font-family: var(--ed-font); font-size: var(--ed-size); }
    .term-out { flex: 1; overflow: auto; margin: 0; padding: 6px 10px; white-space: pre-wrap; word-break: break-all; color: var(--fg); }
    .term-out .err { color: var(--st-untracked); } .term-out .cmd { color: var(--fg2); } .term-out .cmd b { color: var(--acc); font-weight: 400; }
    .term-out .code { color: var(--mut); }
    .term-line { display: flex; align-items: flex-start; gap: 6px; padding: 4px 10px; border-top: 1px solid var(--border); background: var(--bg2); }
    .term-prompt { color: var(--acc); white-space: nowrap; max-width: 40%; overflow: hidden; text-overflow: ellipsis; direction: rtl; }
    .term-line textarea { flex: 1; background: transparent; border: 0; outline: 0; color: var(--fg2); font: inherit; resize: none;
      padding: 0; margin: 0; line-height: 1.35; max-height: 40vh; overflow-y: auto; white-space: pre; }`;
  document.head.appendChild(css);
  ide.onDispose(() => css.remove());

  const esc = (s) => s.replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));
  const key = () => ide.project()?.root || '';
  function session(k = key()) {
    let x = st.sessions.get(k);
    if (!x) {
      x = { out: document.createElement('pre'), cwd: k || null, running: null };
      x.out.className = 'term-out';
      st.sessions.set(k, x);
    }
    return x;
  }
  const cur = () => session();
  const write = (x, html) => {
    const o = x.out;
    const stick = o.scrollTop + o.clientHeight >= o.scrollHeight - 4;
    o.insertAdjacentHTML('beforeend', html);
    if (o.childNodes.length > 4000) for (let i = 0; i < 500; i++) o.firstChild.remove();   // keep it light
    if (stick) o.scrollTop = o.scrollHeight;
  };
  const showPrompt = () => {
    const x = cur();
    if (st.prompt) { st.prompt.textContent = `${x.cwd || ''} ${x.running ? '…' : '>'}`; st.prompt.title = x.cwd || ''; }
  };
  // the active project's session into the panel
  function attach() {
    if (!st.el) return;
    const x = cur();
    const old = st.el.querySelector('.term-out');
    if (old !== x.out) { old ? old.replaceWith(x.out) : st.el.querySelector('.term').prepend(x.out); }
    showPrompt();
  }
  const byRun = (id) => [...st.sessions.values()].find((x) => x.running === id);

  ide.backend.on('out', (d) => { const x = byRun(d.id); if (x) write(x, `<span class="${d.err ? 'err' : ''}">${esc(d.text)}</span>`); });
  ide.backend.on('exit', (d) => {
    const x = byRun(d.id); if (!x) return;
    x.running = null; x.cwd = d.cwd || x.cwd;
    if (d.code) write(x, `<div class="code">exit ${d.code}</div>`);
    if (x === cur()) showPrompt();
  });

  async function run(cmd) {
    const x = cur();
    if (x.running) {                      // the command asks for something (a code, an answer): a line to its stdin
      write(x, `<div class="cmd"><i>${esc(cmd)}</i></div>`);
      return ide.backend.call('input', { id: x.running, text: cmd }).catch((e) => write(x, `<div class="err">${esc(String(e.message || e))}</div>`));
    }
    if (cmd === 'clear' || cmd === 'cls') { x.out.innerHTML = ''; return; }
    st.history = [cmd, ...st.history.filter((y) => y !== cmd)].slice(0, 200);
    ide.storage.set('history', st.history);
    st.hi = -1;
    write(x, `<div class="cmd"><b>${esc(x.cwd || '')}&gt;</b> ${esc(cmd)}</div>`);
    try {
      const r = await ide.backend.call('run', { cmd, cwd: x.cwd });
      x.running = r.id; showPrompt();
    } catch (e) { write(x, `<div class="err">${esc(String(e.message || e))}</div>`); }
  }

  ide.views.register('terminal', {
    title: 'Terminal', area: 'bottom', description: 'run commands in the project folder',
    keys: {
      'Ctrl+C': () => {
        const sel = String(window.getSelection() || '');
        if (sel) return navigator.clipboard?.writeText(sel);        // a selection: copy it, as terminals do
        const x = cur();
        if (x.running) { ide.backend.call('kill', { id: x.running }); write(x, '<div class="code">^C</div>'); }
      },
      'Ctrl+L': () => { cur().out.innerHTML = ''; },
    },
    create(el) {
      el.innerHTML = '<div class="term"><div class="term-line"><span class="term-prompt"></span><textarea rows="1" spellcheck="false" placeholder="a command (Enter; Shift+Enter: a new line)"></textarea></div></div>';
      st.el = el; st.input = el.querySelector('textarea'); st.prompt = el.querySelector('.term-prompt');
      attach();
      const fit = () => { const t = st.input; t.style.height = 'auto'; t.style.height = `${t.scrollHeight}px`; };
      const set = (v) => { st.input.value = v; fit(); st.input.setSelectionRange(v.length, v.length); };
      st.input.addEventListener('input', fit);
      st.input.addEventListener('keydown', (e) => {
        const t = st.input, v = t.value;
        if (e.key === 'Enter' && !e.shiftKey) {
          const c = v.replace(/\r\n?/g, '\n').replace(/^\s*\n|\s+$/g, '');
          set(''); if (c.trim()) run(c); e.preventDefault();
        } else if ((e.key === 'ArrowUp' && !v.slice(0, t.selectionStart).includes('\n'))
                || (e.key === 'ArrowDown' && !v.slice(t.selectionEnd).includes('\n'))) {   // the first / last line: the history
          st.hi = Math.max(-1, Math.min(st.history.length - 1, st.hi + (e.key === 'ArrowUp' ? 1 : -1)));
          set(st.hi >= 0 ? st.history[st.hi] : '');
          e.preventDefault();
        }
      });
      el.addEventListener('mouseup', () => { if (!String(window.getSelection() || '')) st.input.focus(); });
      return { focus: () => st.input.focus(), shown: () => { attach(); st.input.focus(); }, dispose: () => { st.el = null; } };
    },
  });
  ide.commands.register({ id: 'terminal.show', title: 'Terminal', run: () => ide.views.show('terminal') });
  ide.commands.register({ id: 'terminal.run', title: 'Terminal: Run a Command', description: 'args {cmd}: shown and run in the Terminal panel',
    run: async (args = {}) => { ide.views.show('terminal'); if (args.cmd) await run(args.cmd); } });
  ide.menus.add('View', 'terminal.show');
  ide.events.on('project', () => attach());
}
