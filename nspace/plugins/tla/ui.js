// TLA+ in the window: SANY's problems come as the editor's diagnostics (the backend checks a spec when it is saved);
// the TLC panel (bottom) model-checks the spec of the active tab, its output streamed in, every "line L, col C of
// module M" a link to that place. Commands: TLA+: Check the Spec (SANY), TLA+: Model-Check with TLC, TLA+: Stop TLC.
export function activate(ide) {
  const st = { el: null, out: null, head: null, run: null, dir: null, text: '' };
  const css = document.createElement('style');
  css.textContent = `
    .tlc { display: flex; flex-direction: column; height: 100%; }
    .tlc-head { display: flex; align-items: center; gap: 8px; padding: 4px 10px; border-bottom: 1px solid var(--border); background: var(--bg2); }
    .tlc-head .grow { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fg2); }
    .tlc-head .ok { color: var(--st-added); } .tlc-head .bad { color: var(--st-untracked); }
    .tlc-head button { font: inherit; padding: 1px 10px; cursor: pointer; }
    .tlc-out { flex: 1; overflow: auto; margin: 0; padding: 6px 10px; white-space: pre-wrap; font-family: var(--ed-font); font-size: var(--ed-size); }
    .tlc-out a { color: var(--acc); cursor: pointer; text-decoration: underline; }
    .tlc-out .err { color: var(--st-untracked); } .tlc-out .st { color: var(--fg2); font-weight: 600; }`;
  document.head.appendChild(css);
  ide.onDispose(() => css.remove());
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const LOC = /line (\d+), col(?:umn)? (\d+)(?: to line (\d+), col(?:umn)? (\d+))? of module (\w+)/g;
  // a line of output: its places as links, errors and state headers marked
  const render = (line) => {
    let html = esc(line).replace(LOC, (m, l, c, l2, c2, mod) => `<a data-mod="${mod}" data-l="${l}" data-c="${c}" data-l2="${l2 || l}" data-c2="${c2 || c}">${m}</a>`);
    if (/^Error:/.test(line)) html = `<span class="err">${html}</span>`;
    else if (/^State \d+:/.test(line)) html = `<span class="st">${html}</span>`;
    return html + '\n';
  };
  let part = '';
  const write = (text) => {
    if (!st.out) return;
    const lines = (part + text).split('\n');
    part = lines.pop();
    const stick = st.out.scrollTop + st.out.clientHeight >= st.out.scrollHeight - 4;
    st.out.insertAdjacentHTML('beforeend', lines.map(render).join(''));
    if (stick) st.out.scrollTop = st.out.scrollHeight;
  };
  const head = (html) => { if (st.head) st.head.innerHTML = html; };
  const specOf = () => {
    const f = ide.editor.active()?.file;
    return f && /\.(tla|cfg)$/i.test(f) ? f : null;
  };

  ide.backend.on('tlc.out', (d) => { if (d.id === st.run) { st.text += d.text; write(d.text); } });
  ide.backend.on('tlc.exit', (d) => {
    if (d.id !== st.run) return;
    if (part) write('\n');
    st.run = null;
    const s = d.summary || {};
    const counts = s.distinct != null ? ` · ${s.generated} states generated, ${s.distinct} distinct` : '';
    const ok = s.result === 'ok';
    head(`<span class="grow"><b class="${ok ? 'ok' : 'bad'}">${ok ? '✓' : '✗'} ${esc(s.message || `TLC exit ${d.code}`)}</b>${esc(counts)}</span><button data-a="again">Run again</button>`);
    ide.ui.toast(`TLC: ${s.message || `exit ${d.code}`}`);
  });

  async function tlc(args = {}) {
    const file = args.file || specOf();
    ide.views.show('tla.tlc');
    if (!file) return ide.ui.toast('TLC: open a .tla spec (or its .cfg) first');
    if (st.run) await stop();
    if (st.out) st.out.innerHTML = '';
    part = ''; st.text = '';
    try {
      const r = await ide.backend.call('tlc', { file, cfg: args.cfg });
      st.run = r.id; st.dir = r.dir; st.last = { file, cfg: args.cfg };
      head(`<span class="grow">⏳ ${esc(r.cmd)}</span><button data-a="stop">Stop</button>`);
    } catch (e) {
      head(`<span class="grow bad">${esc(e.message || e)}</span>`);
    }
  }
  async function stop() {
    if (!st.run) return;
    await ide.backend.call('stop', { id: st.run }).catch(() => {});
  }
  async function check() {
    const file = specOf();
    if (!file) return ide.ui.toast('SANY: open a .tla spec first');
    ide.ui.status('SANY…', true);
    try {
      const r = await ide.backend.call('check', { file: file.replace(/\.cfg$/i, '.tla') });
      const n = (r.items || []).length + Object.values(r.others || {}).reduce((a, v) => a + v.length, 0);
      ide.ui.status(r.ok ? `SANY: no errors${n ? ` (${n} warnings)` : ''}` : `SANY: ${n} problem${n > 1 ? 's' : ''} (F2: the next one)`);
    } catch (e) { ide.ui.status(''); ide.ui.toast(`SANY: ${e.message || e}`); }
  }

  ide.views.register('tla.tlc', {
    title: 'TLC', area: 'bottom', description: 'TLA+: model-check the spec with TLC',
    keys: { 'Ctrl+C': () => { if (!String(window.getSelection() || '')) stop(); } },
    create(el) {
      el.innerHTML = '<div class="tlc"><div class="tlc-head"><span class="grow">TLA+ · TLC model-checks the spec of the active tab with its &lt;Spec&gt;.cfg</span><button data-a="run">Run TLC</button></div><pre class="tlc-out" tabindex="0"></pre></div>';
      st.el = el; st.out = el.querySelector('.tlc-out'); st.head = el.querySelector('.tlc-head');
      el.addEventListener('click', (e) => {
        const a = e.target.closest('a[data-mod]');
        if (a && st.dir) {
          ide.editor.open(`${st.dir}/${a.dataset.mod}.tla`, { line: +a.dataset.l, col: +a.dataset.c });
          return;
        }
        const b = e.target.closest('button[data-a]');
        if (!b) return;
        if (b.dataset.a === 'stop') stop();
        else if (b.dataset.a === 'again') tlc(st.last || {});
        else tlc();
      });
      return { focus: () => st.out.focus(), dispose: () => { st.el = st.out = st.head = null; } };
    },
  });
  ide.commands.register({ id: 'tla.check', title: 'TLA+: Check the Spec (SANY)', description: 'parse and semantic errors of the active .tla: in the editor', run: check });
  ide.commands.register({ id: 'tla.tlc', title: 'TLA+: Model-Check with TLC', description: 'args {file?, cfg?}: TLC on the spec (its <Spec>.cfg), in the TLC panel', run: tlc });
  ide.commands.register({ id: 'tla.stop', title: 'TLA+: Stop TLC', run: stop });
  ide.menus.add('Analysis', 'tla.check');
  ide.menus.add('Analysis', 'tla.tlc');
}
