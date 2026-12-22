// Agents: the agent sessions of the project on the left (Ctrl+2 in the switcher), the chat of the chosen session on
// the right (Ctrl+4). Connect the project to an agent (Claude Code) and the service follows its sessions in the
// project's folder. A click on a session opens its chat and makes it the project's session (voice and plugins send
// there); Enter in the chat sends a message into the session's inbox (hooks / MCP / pipe deliver it). Children
// (subagents, sessions started by a session) are under their session. Archived and scheduler-made sessions are left
// out unless "Show archived". The agent writes into the chat too: ide_command('agents.chat.send', {text}).
// how a queued message reaches the session (chat rpc: delivery)
const DELIVERY = {
  direct: 'Delivering: nspace writes into the session itself (Claude Code\'s own channel), its agent gets the message at once',
  channel: 'Delivering through the nspace channel…',
  mcp: 'Waits for the agent\'s next call to nspace: the session does not listen yet. nspace asks a new session to start its listener when it begins its first turn; in an older one ask the agent to run `nspace listen --once` as a background command',
  listen: 'Delivering: the session listens to nspace (nspace listen), its agent gets the message at once',
  restart: 'The message waits: nspace is not connected in this session (it started while the nspace service was not running, or before nspace was registered for the project). Restart the session in Claude; sessions started from now on connect even when the service starts later',
  none: 'nspace is not registered for this project: Connect Claude in the Agents panel, then restart the session',
};
export function activate(ide) {
  const css = document.createElement('style');
  css.textContent = `
    .ag { display: flex; flex-direction: column; flex: 1; min-height: 0; }
    .ag-head { display: flex; align-items: center; gap: 6px; padding: 4px 8px; border-bottom: 1px solid var(--border); color: var(--fg2); }
    .ag-head .grow { flex: 1; }
    .ag-list { flex: 1; overflow: auto; outline: none; }
    .ag-find { padding: 4px 8px; border-bottom: 1px solid var(--border); }
    .ag-find input { width: 100%; box-sizing: border-box; }
    .ag-row.grp .t { color: var(--mut); font-style: italic; }
    .ag-row { display: flex; align-items: center; gap: 6px; padding: 3px 8px; cursor: pointer; white-space: nowrap; }
    .ag-row:hover { background: var(--hover); }
    .ag-row.sel { background: var(--sel); color: var(--selfg); }
    .ag-row .tw { width: 12px; color: var(--mut); text-align: center; flex: none; }
    .ag-row .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--mut); flex: none; }
    .ag-row .dot.on { background: var(--st-new); }
    .ag-row .t { overflow: hidden; text-overflow: ellipsis; flex: 1; }
    .ag-row .w { color: var(--mut); font-size: .9em; }
    .ag-wt { padding: 0 8px 2px; color: var(--mut); font-size: .9em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .ag-row.arch .t { color: var(--mut); font-style: italic; }
    .ag-empty { padding: 12px; color: var(--fg2); line-height: 1.6; }
    .ag-empty button { margin-top: 6px; }
    .ag-chat { display: flex; flex-direction: column; flex: 1; min-height: 0; position: relative; }
    /* a visualization the agent sent: a link that opens it */
    .ag-viz { display: flex; align-items: center; gap: 8px; }
    .ag-walk { margin: 6px 0; padding: 0; list-style: none; counter-reset: w; }
    .ag-whead { display: flex; gap: 6px; align-items: center; margin: 6px 0 0; color: var(--mut); }
    .ag-whead button { font: inherit; }
    .ag-walk li { display: flex; gap: 8px; align-items: flex-start; padding: 4px 0; counter-increment: w; }
    .ag-walk li::before { content: counter(w) "."; color: var(--mut); min-width: 1.4em; text-align: right; padding-top: 3px; }
    .ag-wbtn { flex: none; width: 24px; height: 22px; border-radius: 4px; border: 1px solid var(--line); background: var(--bg2);
      color: var(--acc); cursor: pointer; font-size: 10px; }
    .ag-wbtn:hover, .ag-wbtn.on { background: var(--acc); color: var(--bg); border-color: var(--acc); }
    .ag-wtext { flex: 1; min-width: 0; }
    .ag-wtext p { margin: 0; }
    .ag-wat { display: block; color: var(--mut); font-size: .85em; font-family: var(--mono-font, monospace); }
    .ag-vbtn { border: 1px solid var(--acc); color: var(--fg2); background: transparent; border-radius: 6px; padding: 3px 10px;
      cursor: pointer; font: inherit; text-align: left; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .ag-vbtn:hover:not(:disabled) { background: var(--bg3); }
    .ag-vbtn:disabled { border-color: var(--border); color: var(--mut); cursor: default; }
    .ag-viz .id { color: var(--mut); font-size: .85em; white-space: nowrap; }
    /* a call of the static analysis: what went in (always shown), what came out (unfolds), the raw JSON */
    .ag-st { border: 1px solid var(--border); border-left: 3px solid var(--acc); border-radius: 6px; padding: 6px 10px; font-size: .92em; }
    .ag-st .hd { display: flex; gap: 8px; align-items: baseline; }
    .ag-st .hd b { color: var(--fg); font-weight: 600; } .ag-st .hd .stt { margin-left: auto; color: var(--mut); white-space: nowrap; }
    .ag-st .hd .stt.ok { color: #98c379; } .ag-st .hd .stt.err { color: #e06c75; }
    .ag-st table { border-collapse: collapse; margin: 4px 0 2px; }
    .ag-st td { padding: 1px 10px 1px 0; vertical-align: top; } .ag-st td:first-child { color: var(--mut); white-space: nowrap; }
    .ag-st details { margin-top: 4px; } .ag-st summary { cursor: pointer; color: var(--mut); }
    .ag-st ol { margin: 4px 0; padding-left: 22px; } .ag-st li { margin: 1px 0; }
    .ag-st .k { color: var(--mut); font-size: .85em; } .ag-st .at { color: var(--mut); font-size: .85em; }
    .ag-st pre { max-height: 300px; overflow: auto; background: var(--edit); padding: 6px; border-radius: 4px; font-size: .85em; white-space: pre-wrap; }
    .ag-st .warn { color: #d19a66; }
    /* Files: what the session's agent sent, a tab of its own next to Chat */
    .ag-files { display: flex; flex-direction: column; flex: 1; min-height: 0; }
    .ag-files .tabs { display: flex; gap: 2px; padding: 4px 8px 0; border-bottom: 1px solid var(--border); background: var(--bg2); }
    .ag-files .tabs span { padding: 4px 12px; cursor: pointer; color: var(--mut); border-bottom: 2px solid transparent; }
    .ag-files .tabs span.on { color: var(--fg2); border-bottom-color: var(--acc); }
    .ag-files .list { overflow: auto; flex: 1; padding: 4px 0; }
    .ag-files .it { display: flex; flex-direction: column; gap: 2px; padding: 6px 12px; cursor: pointer; border-bottom: 1px solid var(--border); }
    .ag-files .it:hover { background: var(--bg3); }
    .ag-files .it.missing { opacity: .5; cursor: default; }
    .ag-files .it .t { color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .ag-files .it .d { color: var(--mut); font-size: .85em; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .ag-files .empty { padding: 10px 12px; color: var(--mut); }
    .ag-msgs { flex: 1; min-height: 0; overflow: auto; padding: 8px 10px; display: flex; flex-direction: column; gap: 16px; }
    .ag-m { line-height: 1.45; white-space: pre-wrap; word-break: break-word; color: var(--fg); }
    /* a message and, under it, always there, its copy button (two squares) */
    .ag-w { display: flex; flex-direction: column; align-items: flex-start; gap: 2px; }
    .ag-w.user { align-items: flex-end; }
    .ag-w.assistant { align-items: stretch; } .ag-w.assistant > .ag-cp { align-self: flex-start; }
    .ag-w > .ag-m.user { align-self: auto; }
    .ag-cp { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 20px; padding: 0;
      border: 0; border-radius: 4px; background: none; color: var(--mut); cursor: pointer; }
    .ag-cp svg { width: 14px; height: 14px; }
    .ag-cp:hover { color: var(--fg); background: var(--bg3); }
    .ag-cp.done { color: var(--acc); }
    .ag-m.user { align-self: flex-end; max-width: 85%; background: var(--bg3); border-radius: 8px; padding: 5px 9px; }
    .ag-m.tool { font-family: var(--ed-font); font-size: .88em; color: var(--fg2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .ag-m.tool::before { content: '▸ '; color: var(--mut); }
    .ag-m.queued { opacity: .75; border: 1px dashed var(--border); }
    .ag-m.ide::after { content: '  · IDE'; color: var(--mut); font-size: .85em; }
    .ag-m.sent::after { content: '  · IDE, delivered'; }
    .ag-m.queued::after { content: '  · queued'; color: var(--mut); font-size: .85em; }
    .ag-m.speak::before { content: '🔊 '; }
    .ag-m.voicing { opacity: .7; border: 1px dashed var(--border); font-style: italic; }
    .ag-tools .ag-m.after-speak { white-space: normal; color: var(--fg2); padding-left: 12px; }
    .ag-m pre { background: var(--bg2); padding: 6px 8px; border-radius: 4px; overflow: auto; white-space: pre; font-family: var(--ed-font); font-size: .9em; }
    .ag-m code { font-family: var(--ed-font); font-size: .92em; background: var(--bg2); padding: 0 3px; border-radius: 3px; }
    .ag-tools { color: var(--fg2); font-size: .9em; }
    .ag-tools summary { cursor: pointer; color: var(--mut); list-style: none; }
    .ag-tools summary::before { content: '▸ '; } .ag-tools[open] summary::before { content: '▾ '; }
    .ag-tools .ag-m.tool { padding-left: 12px; }
    .ag-note { align-self: center; color: var(--mut); font-size: .85em; border-top: 1px solid var(--border); padding-top: 4px; }
    /* a session nspace runs: its permission mode and a stop button in the head; a new one: the first message */
    .ag-mode { background: var(--edit); color: var(--fg); border: 1px solid var(--border); border-radius: 3px; font: inherit; font-size: .85em; padding: 0 2px; max-width: 150px; }
    .ag-head .stop { color: #e06c75; }
    .ag-new { color: var(--fg2); line-height: 1.5; padding: 4px 2px; }
    .ag-new b { color: var(--fg); }
    .ag-new .modes { margin-top: 8px; display: grid; grid-template-columns: auto 1fr; gap: 2px 8px; font-size: .9em; }
    .ag-new .modes label { display: contents; cursor: pointer; } .ag-new .modes .d { color: var(--mut); }
    /* skills: typed as /name at the start of the message */
    .ag-input { position: relative; }
    .ag-sk { position: absolute; left: 8px; right: 8px; bottom: 100%; max-height: 260px; overflow: auto; background: var(--bg2);
      border: 1px solid var(--border); border-radius: 4px; box-shadow: 0 -4px 14px rgba(0,0,0,.35); z-index: 5; padding: 2px 0; }
    .ag-sk .it { display: flex; gap: 8px; padding: 3px 8px; cursor: pointer; white-space: nowrap; overflow: hidden; }
    .ag-sk .it.sel, .ag-sk .it:hover { background: var(--hover); }
    .ag-sk .nm { color: var(--acc); flex: none; } .ag-sk .d { color: var(--mut); overflow: hidden; text-overflow: ellipsis; }
    .ag-sk .w { color: var(--mut); font-size: .85em; flex: none; margin-left: auto; }
    .ag-input { display: flex; gap: 6px; padding: 6px 8px; border-top: 1px solid var(--border); background: var(--bg2); align-items: flex-end; }
    .ag-input textarea { flex: 1; resize: none; min-height: 4.6em; max-height: 16em; background: var(--edit); color: var(--fg); border: 1px solid var(--border); border-radius: 4px; padding: 4px 6px; font: inherit; outline: none; }
    .ag-input textarea:focus { border-color: var(--acc); }
    /* one height always (5 lines): the chat above it does not jump as rows come and go */
    .ag-act { padding: 3px 8px 4px; background: var(--bg2); border-top: 1px solid var(--border); font-size: .9em; color: var(--fg2); position: relative;
      height: calc(5 * 1.7em + 7px); box-sizing: border-box; overflow: hidden; flex: none; }
    .ag-act .ic.idle { color: var(--mut); }
    /* the agent's turn: working for how long, the skills it used, what runs now; a thin running bar while it works */
    .ag-act .turn { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; line-height: 1.7; }
    .ag-act .turn b { color: var(--fg); font-weight: 600; }
    .ag-act .skill { border: 1px solid var(--acc); color: var(--acc); border-radius: 9px; padding: 0 7px; font-size: .92em; white-space: nowrap; }
    .ag-act .bar { position: absolute; left: 0; right: 0; top: -1px; height: 2px; overflow: hidden; }
    .ag-act .bar::after { content: ''; position: absolute; top: 0; bottom: 0; width: 30%; background: var(--acc); animation: ag-bar 1.4s ease-in-out infinite; }
    @keyframes ag-bar { from { left: -30%; } to { left: 100%; } }
    .ag-mw { flex: 1; min-height: 0; position: relative; display: flex; flex-direction: column; }
    .ag-down { position: absolute; left: 50%; transform: translateX(-50%); bottom: 12px; height: 30px; padding: 0 14px 0 12px;
      border-radius: 15px; border: none; background: var(--acc); color: var(--bg); cursor: pointer; font: inherit; font-weight: 600;
      box-shadow: 0 3px 12px rgba(0,0,0,.5); z-index: 4; display: flex; align-items: center; gap: 6px; }
    .ag-down[hidden] { display: none; }
    .ag-down:hover { filter: brightness(1.15); }
    .ag-act .it { display: flex; gap: 6px; align-items: center; white-space: nowrap; overflow: hidden; line-height: 1.6; }
    .ag-act .nm { color: var(--fg); } .ag-act .dt { overflow: hidden; text-overflow: ellipsis; color: var(--mut); }
    .ag-act .it.failed .ic { color: #e06c75; } .ag-act .it.done .ic { color: #98c379; }
    .ag-act .it.running .ic { display: inline-block; animation: ag-spin 1s linear infinite; }
    @keyframes ag-spin { to { transform: rotate(360deg); } }
    .ag-act .play { margin-left: auto; flex: none; border: 1px solid var(--acc); color: var(--acc); background: transparent; border-radius: 3px; padding: 0 8px; cursor: pointer; font: inherit; }
    .ag-act .play:hover { background: var(--acc); color: var(--bg); }
    .ag-send { flex: none; width: 26px; height: 26px; padding: 0; border: none; border-radius: 50%; background: transparent;
      color: var(--mut); cursor: pointer; display: grid; place-items: center; }
    .ag-send:hover:not(:disabled) { color: var(--acc); background: var(--hover); }
    .ag-send:disabled { opacity: .35; cursor: default; }`;
  document.head.appendChild(css);
  ide.onDispose(() => css.remove());

  const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const ago = (t) => {
    if (!t) return '';
    const s = Date.now() / 1000 - t;
    return s < 60 ? 'now' : s < 3600 ? `${Math.floor(s / 60)}m` : s < 86400 ? `${Math.floor(s / 3600)}h` : `${Math.floor(s / 86400)}d`;
  };
  // a little markdown: ``` blocks, `code`, the rest as text
  const md = (t) => esc(t).replace(/```[a-zA-Z0-9_-]*\n?([\s\S]*?)```/g, (_, c) => `<pre>${c}</pre>`).replace(/`([^`\n]+)`/g, '<code>$1</code>').replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');

  const root = () => ide.project()?.root || '';
  const st = { list: null, chat: null, perProject: new Map(), archived: ide.storage.get('archived', false), timer: null, voice: null };
  const mine = () => {
    const k = root();
    if (!st.perProject.has(k)) {
      // the list as it was last time: shown at once, the service's answer replaces it
      const c = ide.storage.get(`list:${k}`, null);
      st.perProject.set(k, { connected: c?.connected ?? null, available: c?.available, sessions: c?.sessions || [], open: new Set(),
                             sel: ide.storage.get(`sel:${k}`, null), chats: new Map() });
    }
    return st.perProject.get(k);
  };
  const keyOf = (s) => (s ? s.gkey || `${s.id}${s.child ? `/${s.child}` : ''}` : '');

  // ------------------------------------------------------------------------------------------- the list (left)
  // the service's answer: only the latest call's is shown (an older one, slower, put back what was before); until
  // the first answer the list says it loads (not "no sessions", not Connect); the service not answering yet (it
  // starts): asked again, every 2 s for a minute
  let loads = 0, retry = null, retries = 0;
  async function loadList() {
    const p = mine(), r = root(), n = ++loads;
    clearTimeout(retry);
    if (!r) { p.connected = []; return drawList(); }
    p.loading = true;
    if (!p.loaded) drawList();
    try {
      const a = await ide.backend.call('agents', { root: r });
      const ss = a.connected.length ? (await ide.backend.call('sessions', { root: r, archived: st.archived })).sessions : [];
      if (n !== loads) return;
      p.connected = a.connected; p.available = a.available; p.sessions = ss;
      p.error = null; p.loaded = true; retries = 0;
      if (!st.archived) ide.storage.set(`list:${r}`, { connected: p.connected, available: p.available, sessions: p.sessions });
    } catch (e) {
      if (n !== loads) return;
      p.error = String(e.message || e);
      if (retries++ < 30) retry = setTimeout(loadList, 2000);
    }
    p.loading = false;
    if (r === root()) drawList();
  }
  // a session's children: the sessions it started first (each a session of its own), then its subagents' runs in a
  // group of their own (they are calls inside it, not sessions - they hid the child sessions)
  const kidsOf = (s) => {
    if (s.group) return s.items;
    if (s.sub) return [];
    const subs = (s.children || []).map((c) => ({ ...c, child: c.id, id: s.id, sub: true }));
    return [...(s.sessions || []),
      ...(subs.length ? [{ group: true, id: s.id, gkey: `${s.id}#subagents`, title: `Subagents (${subs.length})`, items: subs }] : [])];
  };
  // the filter (by title): the sessions that match, with the ones above them opened to show them
  function rows() {
    const p = mine(), out = [], q = (st.filter || '').trim().toLowerCase();
    const hit = (s) => !q || (!s.group && (s.title || s.id || '').toLowerCase().includes(q)) || kidsOf(s).some(hit);
    const walk = (xs, depth, parent) => {
      for (const s of xs) {
        if (!hit(s)) continue;
        const kids = kidsOf(s), key = keyOf(s);
        out.push({ s, depth, key, kids: kids.length, parent });
        if (kids.length && (q ? kids.some(hit) : p.open.has(key))) walk(kids, depth + 1, key);
      }
    };
    walk(p.sessions, 0, null);
    return out;
  }
  function drawList() {
    const el = st.list; if (!el) return;
    const p = mine();
    const head = el.querySelector('.ag-head'), list = el.querySelector('.ag-list');
    const names = (p.connected || []).map((a) => p.available?.[a] || a).join(', ');
    head.innerHTML = `<span>${esc(names || 'No agent')}</span><span class="grow"></span>
      <button class="tb" data-a="new" title="A new Claude Code session in this project, run by nspace">＋</button><button class="tb" data-a="refresh" title="Refresh">⟳</button><button class="tb" data-a="menu" title="More">⋯</button>`;
    if (!root()) { list.innerHTML = '<div class="ag-empty">No project</div>'; return; }
    if (p.connected && !p.connected.length && p.loaded) {
      list.innerHTML = `<div class="ag-empty">No agent is connected to this project.<br>
        Connected, its sessions in the project's folder are followed: the list here, their chats on the right.<br>
        ${Object.entries(p.available || { claude: 'Claude Code' }).map(([k, v]) => `<button class="btn" data-connect="${esc(k)}">Connect ${esc(v)}</button>`).join(' ')}</div>`;
      return;
    }
    const rs = rows();
    if (!rs.length) {
      list.innerHTML = `<div class="ag-empty">${p.error ? esc(p.error) : !p.loaded ? 'Loading the sessions…' : st.filter ? 'No session with this in its title' : 'No sessions in this project yet'}</div>`;
      return;
    }
    const selKey = keyOf(p.sel);
    list.innerHTML = rs.map((r, i) => `<div class="ag-row ${r.key === selKey ? 'sel' : ''} ${r.s.archived ? 'arch' : ''} ${r.s.group ? 'grp' : ''}" data-i="${i}" style="padding-left:${8 + r.depth * 14}px" title="${esc(r.s.title)}">
      <span class="tw">${r.kids ? (p.open.has(r.key) ? '⌄' : '›') : ''}</span>${r.s.group ? '' : `<span class="dot ${r.s.active ? 'on' : ''}"></span>`}
      <span class="t">${esc(r.s.title || r.s.id)}</span><span class="w">${r.s.group ? '' : ago(r.s.last_seen)}</span></div>`).join('');
  }
  function choose(r) {
    const p = mine();
    if (r.s.group) { p.open.has(r.key) ? p.open.delete(r.key) : p.open.add(r.key); p.sel = { ...(p.sel || {}), gkey: null }; return drawList(); }
    p.sel = { id: r.s.id, child: r.s.child || null, title: r.s.title, sub: !!r.s.sub };
    ide.storage.set(`sel:${root()}`, p.sel);          // the project's chat comes back after a restart
    if (!r.s.sub) ide.agent.use(r.s.id).catch(() => {});     // voice and ide.agent.send go here now
    drawList();
    ide.views.show('agents.chat', { focus: false });
    drawChat(true);
    drawFiles();
  }

  // a new session: the chat shows a draft; its first message starts `claude -p` in the project (the backend's start)
  function newSession() {
    const p = mine();
    if (!root()) return ide.ui.toast('No project');
    p.sel = { draft: true, id: '', title: 'New session' };
    drawList();
    ide.views.show('agents.chat');
    drawChat(true);
  }
  async function skillsOf() {
    const p = mine();
    if (!p.skills || Date.now() - p.skills.at > 30000) {
      try { p.skills = { at: Date.now(), ...(await ide.backend.call('skills', { root: root() })) }; } catch { p.skills = { at: Date.now(), skills: [], modes: [] }; }
    }
    return p.skills;
  }

  ide.views.register('agents.sessions', {
    title: 'Agents', area: 'left', description: 'agent sessions of the project', switcher: '2', always: true,
    global: true,                          // one list for all projects: it shows the active project's sessions itself
    create(el) {
      el.innerHTML = '<div class="ag"><div class="ag-head"></div><div class="ag-find"><input placeholder="Find a session by its title" spellcheck="false"></div><div class="ag-list" tabindex="0"></div></div>';
      st.list = el;
      const list = el.querySelector('.ag-list');
      const find = el.querySelector('.ag-find input');
      find.value = st.filter || '';
      find.oninput = () => { st.filter = find.value; drawList(); };
      find.onkeydown = (e) => {
        if (e.key === 'Escape' && find.value) { find.value = ''; st.filter = ''; drawList(); e.preventDefault(); e.stopPropagation(); }
        else if (e.key === 'ArrowDown' || e.key === 'Enter') {          // into the list: its first match chosen
          const r = rows().find((x) => !x.s.group);
          if (r) { choose(r); list.focus(); }
          e.preventDefault();
        }
      };
      el.addEventListener('click', async (e) => {
        const b = e.target.closest('[data-connect]');
        if (b) {                           // connected at once; the agent's setup and its sessions come after
          b.disabled = true; b.textContent = 'Connecting…';
          try { await ide.backend.call('connect', { root: root(), agent: b.dataset.connect }); } catch (err) { ide.ui.toast(String(err.message || err)); }
          return loadList();
        }
        const a = e.target.closest('[data-a]');
        if (a?.dataset.a === 'refresh') return loadList();
        if (a?.dataset.a === 'new') return newSession();
        if (a?.dataset.a === 'menu') {
          const p = mine();
          return ide.ui.menu([
            { title: st.archived ? '✓ Show archived and scheduled' : 'Show archived and scheduled', run: () => { st.archived = !st.archived; ide.storage.set('archived', st.archived); loadList(); } },
            ...(p.connected || []).map((x) => ({ title: `Disconnect ${p.available?.[x] || x}`, run: async () => { await ide.backend.call('disconnect', { root: root(), agent: x }); loadList(); } })),
            ...Object.entries(p.available || {}).filter(([k]) => !(p.connected || []).includes(k)).map(([k, v]) => ({ title: `Connect ${v}`, run: async () => { await ide.backend.call('connect', { root: root(), agent: k }); loadList(); } })),
          ], { x: e.clientX, y: e.clientY });
        }
        const row = e.target.closest('.ag-row');
        if (!row) return;
        const r = rows()[+row.dataset.i];
        if (e.target.closest('.tw') && r.kids) { const o = mine().open; o.has(r.key) ? o.delete(r.key) : o.add(r.key); return drawList(); }
        choose(r);
      });
      list.addEventListener('keydown', (e) => {
        const rs = rows(), p = mine();
        let i = rs.findIndex((r) => r.key === keyOf(p.sel));
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          i = Math.max(0, Math.min(rs.length - 1, i + (e.key === 'ArrowDown' ? 1 : -1)));
          if (rs[i]) { p.sel = { id: rs[i].s.id, child: rs[i].s.child || null, title: rs[i].s.title, sub: !!rs[i].s.sub, gkey: rs[i].s.gkey || null }; drawList(); }
        } else if (e.key === 'Enter' && rs[i]) { choose(rs[i]); if (!rs[i].s.group) ide.views.show('agents.chat'); }
        else if ((e.key === 'ArrowRight' || e.key === 'ArrowLeft') && rs[i]?.kids) {
          e.key === 'ArrowRight' ? p.open.add(rs[i].key) : p.open.delete(rs[i].key); drawList();
        } else return;
        e.preventDefault();
      });
      loadList();
      drawList();                          // the last list at once; the service's below
      return { focus: () => list.focus(), shown: () => loadList(), dispose: () => { st.list = null; } };
    },
  });

  // ------------------------------------------------------------------------------------------- the chat (right)
  async function pull() {
    const p = mine(), s = p.sel;
    if (!s || s.draft || !st.chat?.isConnected) return;
    const k = keyOf(s);
    let c = p.chats.get(k);
    if (!c) { c = { msgs: [], offset: null, queued: [] }; p.chats.set(k, c); }
    // one read at a time (the timer, showing the panel and sending all pull): two reads from the same offset both
    // appended what they got, and the chat showed every message twice
    if (c.reading) { c.again = true; return c.reading; }
    c.reading = (async () => { try { await read(c, s, k); } finally { c.reading = null; } })();
    await c.reading;
    if (c.again) { c.again = false; return pull(); }
  }
  async function read(c, s, k) {
    try {
      const from = c.offset;
      const r = await ide.backend.call('chat', { id: s.id, child: s.child, offset: from });
      if (keyOf(mine().sel) !== k || c.offset !== from) return;
      const first = c.offset == null;
      const grew = r.messages.length || JSON.stringify(r.queued) !== JSON.stringify(c.queued) || r.delivery !== c.delivery
        || JSON.stringify(r.sent || []) !== JSON.stringify(c.sent || []);
      c.activity = r.activity || []; c.progress = r.progress || {}; drawActivity(c);
      if (JSON.stringify(c.headless) !== JSON.stringify(r.headless)) { c.headless = r.headless; drawHead(mine().sel); }
      c.msgs.push(...r.messages); c.offset = r.offset; c.queued = r.queued || []; c.missing = r.missing; c.delivery = r.delivery; c.sent = r.sent || []; c.worktree = r.worktree;
      if (c.msgs.length > 2000) c.msgs.splice(0, c.msgs.length - 2000);
      if (grew || first) drawChat(first);
      if (r.messages.some((m) => m.role === 'viz')) drawFiles();      // the agent sent one: the Files list has it
    } catch (e) { c.error = String(e.message || e); drawChat(false); }
  }
  // over the input: the agent's turn (working for how long, the skills it used, its tool calls running now, from its
  // transcript) and what it runs in nspace (its tool calls with the stages of the jobs they started: the analysis, a
  // visualization, the voice-over...); a ready visualization has a Play button
  const clock = (sec) => { sec = Math.max(0, Math.round(sec)); return sec < 60 ? `${sec} s` : `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`; };
  function drawActivity(c) {
    const el = st.chat?.querySelector('.ag-act'); if (!el) return;
    st.actOf = c;
    const now = Date.now() / 1000;
    const pr = c?.progress || {};
    const lines = [];
    // what the user waits for: is the agent at work, is it speaking, what the visualization does, the long jobs -
    // not the tools it calls
    if (pr.working) {
      lines.push('<div class="bar"></div><div class="it running"><span class="ic">◌</span>'
        + `<b>The agent is working</b><span class="dt">${clock(now - (pr.started || now))}</span></div>`);
    } else {
      lines.push('<div class="it"><span class="ic idle">○</span><span class="dt">The agent waits for you</span></div>');
    }
    const sp = st.speak;
    if (sp) {
      const left = Math.max(0, sp.until - Date.now()) / 1000;
      lines.push(`<div class="it running"><span class="ic">🔊</span><span class="nm">The agent speaks</span>`
        + `<span class="dt">${sp.until ? `${clock(left)} left` : ''}</span></div>`);
    }
    const v = st.viz;
    if (v) {
      const step = v.step ? `step ${v.step} / ${v.steps || '?'}` : 'the intro';
      const left = Math.max(0, (v.total || 0) - (v.t || 0) - (v.playing ? (Date.now() - v.at) / 1000 : 0));
      const name = esc(v.title || v.scenario || 'visualization');
      lines.push(v.ended ? `<div class="it done"><span class="ic">✓</span><span class="nm">${name}</span><span class="dt">played to the end</span></div>`
        : `<div class="it ${v.playing ? 'running' : ''}"><span class="ic">${v.playing ? '▶' : '❚❚'}</span><span class="nm">${name}</span>`
          + `<span class="dt">${v.playing ? '' : 'paused · '}${step}${v.total ? ` · ${clock(left)} left of ${clock(v.total)}` : ''}</span></div>`);
    }
    // nspace's long work for the session (an analysis, a visualization and its voice-over): running, or just done
    // (no Play here: the chat has the visualization's card)
    const jobs = (c?.activity || []).filter((x) => x.kind === 'job' && x.job_kind !== 'speech.say' && x.job_kind !== 'speech.transcribe'
      && (x.state === 'running' || now - (x.ended || now) < 20));
    jobs.sort((a, b) => (b.state === 'running') - (a.state === 'running') || (b.ts || 0) - (a.ts || 0));
    for (const x of jobs) {
      const ic = x.state === 'running' ? '◌' : x.state === 'failed' ? '✕' : '✓';
      const what = x.title || x.name;
      const detail = x.state === 'failed' ? x.error || 'failed' : x.state === 'running' ? `${x.stage || 'running'} · ${clock(now - x.ts)}` : '';
      lines.push(`<div class="it ${x.state}" title="${esc([what, x.stage, x.error].filter(Boolean).join('\n'))}"><span class="ic">${ic}</span>`
        + `<span class="nm">${esc(what)}</span><span class="dt">${esc(detail)}</span></div>`);
    }
    el.innerHTML = lines.join('');
  }
  // the head of a session nspace runs: its permission mode (from its next turn) and, while a turn runs, Stop
  function drawHead(s) {
    const el = st.chat; if (!el) return;
    let box = el.querySelector('.ag-hl');
    if (!box) { box = document.createElement('span'); box.className = 'ag-hl'; el.querySelector('.ag-head [data-a=voice]').before(box); }
    const c = s && !s.draft ? mine().chats.get(keyOf(s)) : null;
    const h = c?.headless;
    if (!h) { box.innerHTML = ''; return; }
    const modes = mine().skills?.modes || [{ id: h.mode || 'acceptEdits', title: '' }];
    if (!mine().skills) skillsOf().then(() => drawHead(mine().sel));
    const html = `${h.running ? '<button class="tb stop" data-a="stop" title="Stop the turn it is in now">■</button>' : ''}<select class="ag-mode" title="Permissions of this session (from its next turn)">${modes.map((m) => `<option value="${esc(m.id)}"${m.id === h.mode ? ' selected' : ''} title="${esc(m.title)}">${esc(m.id)}</option>`).join('')}</select>`;
    if (box.dataset.html === html) return;
    box.dataset.html = html; box.innerHTML = html;
    box.querySelector('.ag-mode').onchange = async (e) => {
      try { await ide.backend.call('set_mode', { id: s.id, mode: e.target.value }); h.mode = e.target.value; } catch (err) { ide.ui.toast(String(err.message || err)); }
    };
    const stop = box.querySelector('[data-a=stop]');
    if (stop) stop.onclick = async () => { await ide.backend.call('stop', { id: s.id }); pull(); };
  }
  // a spoken answer earlier in the same turn (since the user's last message)
  const spokeBefore = (msgs, i) => { for (let j = i - 1; j >= 0 && msgs[j].role !== 'user'; j--) if (msgs[j].kind === 'speak') return true; return false; };
  // the user's voice message to this session while it is being recorded or recognized: shown at once, not when the
  // agent's transcript gets it
  const voicing = (s) => {
    const v = st.voice;
    if (!v || !s || v.session?.id !== s.id) return '';
    return v.state === 'recording' ? 'recording…' : v.state === 'sending' || v.state === 'transcribing' ? 'recognizing…' : '';
  };
  const ICON_COPY = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.3"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 3.5v-.5a1.5 1.5 0 0 0-1.5-1.5H4A1.5 1.5 0 0 0 2.5 3v5A1.5 1.5 0 0 0 4 9.5h.5"/></svg>';
  const ICON_DONE = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 8.5l3 3 7-7"/></svg>';
  const copyBtn = (k) => `<button class="ag-cp" data-k="${k}" title="Copy the message">${ICON_COPY}</button>`;
  // a message bubble with its copy button under it
  const wrap = (side, cls, html, k) => `<div class="ag-w ${side}"><div class="ag-m ${cls}">${html}</div>${copyBtn(k)}</div>`;
  async function copyText(t) {
    try { await navigator.clipboard.writeText(t); } catch {
      const ta = document.createElement('textarea');       // no clipboard API (an old webview): the selection way
      ta.value = t; document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
    }
  }
  function drawChat(reset) {
    const el = st.chat; if (!el) return;
    const p = mine(), s = p.sel;
    const title = el.querySelector('.ag-title'), box = el.querySelector('.ag-msgs'), input = el.querySelector('textarea');
    title.textContent = s ? s.title || s.id : 'No session';
    // under the title: the worktree the session works in (not the main checkout) - it goes on there, whatever the IDE shows
    const wt = s && !s.draft ? mine().chats.get(keyOf(s))?.worktree : null;
    let wel = el.querySelector('.ag-wt');
    if (wt && !wel) { wel = document.createElement('div'); wel.className = 'ag-wt'; el.querySelector('.ag-head').after(wel); }
    if (wel) { wel.textContent = wt ? `worktree ${wt}` : ''; wel.style.display = wt ? '' : 'none'; wel.title = wt ? `The session works in the worktree ${wt}` : ''; }
    drawHead(s);
    input.disabled = !s || s.sub;
    const sb = el.querySelector('.ag-send'); if (sb) sb.disabled = input.disabled || !input.value.trim();
    input.placeholder = !s ? 'Choose a session on the left (Ctrl+Tab 2)' : s.sub ? 'A subagent: read only' : 'A message to the session (Enter; Shift+Enter: a new line)';
    if (!s) { box.innerHTML = '<div class="ag-empty">Choose a session in Agents (Ctrl+Tab, 2)</div>'; return; }
    if (s.draft) {
      input.placeholder = 'The first message (Enter starts the session; / — a skill)';
      const sk = mine().skills;
      const mode = st.newMode || sk?.default_mode || 'acceptEdits';
      box.innerHTML = `<div class="ag-new"><b>A new Claude Code session</b> in ${esc(root())}.<br>nspace runs it (claude -p): the chat here is its window; a message while it works reaches it after its next step.
        Start with <code>/</code> to run a skill.<div class="modes">${(sk?.modes || []).map((m) => `<label><input type="radio" name="ag-mode" value="${esc(m.id)}"${m.id === mode ? ' checked' : ''}><span><b>${esc(m.id)}</b> <span class="d">${esc(m.title)}</span></span></label>`).join('')}</div></div>`;
      box.querySelectorAll('input[name=ag-mode]').forEach((r) => { r.onchange = () => { st.newMode = r.value; }; });
      if (!sk) skillsOf().then(() => { if (mine().sel?.draft) drawChat(false); });
      return;
    }
    const c = p.chats.get(keyOf(s));
    if (!c) { box.innerHTML = '<div class="ag-empty">…</div>'; pull(); return; }
    // while the agent works the chat follows its newest message, unless the user scrolled up to read (15 s)
    const working = !!c.progress?.working && Date.now() - (st.readUp || 0) > 15000;
    const stick = reset || working || box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
    // the agent's tool calls between two messages: one folded line ("▸ 12 actions"), as a chat reads
    const parts = [];
    const results = new Map(c.msgs.filter((x) => x.role === 'result').map((x) => [x.call, x]));
    // sent from the IDE and taken by the agent, not in its transcript yet: shown until it is, in its place by the time
    // it was sent (the agent's later messages below it), not below everything
    const inTranscript = new Set(c.msgs.filter((m) => m.inbox_id).map((m) => m.inbox_id));
    const sent = (c.sent || []).filter((m) => !inTranscript.has(m.id)).sort((a, b) => (a.ts || 0) - (b.ts || 0));
    const sentUpTo = (ts) => { while (sent.length && ts != null && (sent[0].ts || 0) <= ts) { const m = sent.shift(); parts.push(wrap('user', 'user ide sent', esc(m.text), `s${c.sent.indexOf(m)}`)); } };
    for (let i = 0; i < c.msgs.length;) {
      const m = c.msgs[i];
      sentUpTo(m.ts);
      if (m.role === 'result') { i++; continue; }
      if (m.role === 'static') { parts.push(staticCard(m, results.get(m.call), `st${i}`, c.openTools)); i++; continue; }
      if (m.role === 'tool') {
        let j = i; while (j < c.msgs.length && c.msgs[j].role === 'tool') j++;
        const n = j - i, k = `${i}`;
        parts.push(`<details class="ag-tools" data-k="${k}"${c.openTools?.has(k) ? ' open' : ''}><summary>${n} action${n > 1 ? 's' : ''}: ${esc(c.msgs[j - 1].text.split('  ')[0])}${n > 1 ? '…' : ''}</summary>${c.msgs.slice(i, j).map((x) => `<div class="ag-m tool" title="${esc(x.text)}">${esc(x.text)}</div>`).join('')}</details>`);
        i = j;
      } else if (m.role === 'walk') {
        // an answer by showing: its steps as a list, each with a button that shows its place again
        const where = (x) => (x.file ? `${String(x.file).split(/[\\/]/).pop()}${x.line ? `:${x.line}` : ''}` : x.symbol || '')
          + (x.viz?.ids?.length ? `${x.file || x.symbol ? ' · ' : ''}◎ ${x.viz.ids.join(', ')}` : '');
        // played again with its voice (kept a week: the same, at once): all of it, or one step; Stop ends it
        parts.push(`<div class="ag-whead"><button class="ag-wall" data-k="${i}" title="Show the whole walk again with its voice">▶ Play with voice</button><button class="ag-wstop" title="Stop the walk and its voice">■ Stop</button></div>`);
        parts.push(`<ol class="ag-walk">${m.steps.map((x, j) => `<li><button class="ag-wbtn" data-k="${i}" data-s="${j}" title="Show this step again with its voice">▶</button><div class="ag-wtext">${md(x.say || '')}${where(x) ? `<span class="ag-wat">${esc(where(x))}</span>` : ''}</div></li>`).join('')}</ol>`);
        i++;
      } else if (m.role === 'viz') {
        parts.push(`<div class="ag-viz"><button class="ag-vbtn" data-viz="${esc(m.id)}"${m.exists ? '' : ' disabled'} title="${m.exists ? 'Open it in the editor\'s bottom panel' : 'not saved (the agent\'s attempt failed, or it was deleted)'}">▶ ${esc(m.title || m.id)}</button><span class="id">${esc(m.id)}${m.exists ? '' : ' · not saved'}</span></div>`);
        i++;
      } else if (m.role === 'note') { parts.push(`<div class="ag-note">${esc(m.text)}</div>`); i++; }
      else if (m.role === 'assistant' && m.kind !== 'speak' && spokeBefore(c.msgs, i)) {
        // the agent's text after it answered aloud in this turn: its own account of the answer, folded
        const k = `t${i}`;
        parts.push(`<details class="ag-tools" data-k="${k}"${c.openTools?.has(k) ? ' open' : ''}><summary>text reply</summary><div class="ag-m after-speak">${md(m.text)}</div></details>`);
        i++;
      } else {
        parts.push(wrap(m.role, `${m.role}${m.kind === 'speak' ? ' speak' : ''}${m.via ? ' ide' : ''}`, md(m.text), `m${i}`));
        if (m.role === 'assistant' && /^\s*Not logged in\b/i.test(m.text || '') && i === c.msgs.length - 1
            && (!ide.storage.get('signed_in_at', 0) || (+m.ts || 0) > +ide.storage.get('signed_in_at', 0))) {
          parts.push('<div class="ag-note">Claude Code that nspace runs is not signed in (the Claude app signs in only its own sessions). <button class="btn" data-login="1">Sign in…</button> — it runs <code>claude auth login</code> in the Terminal panel: a browser page; paste the code there if it asks.</div>');
        }
        i++;
      }
    }
    box.innerHTML = parts.join('')
      + sent.map((m) => wrap('user', 'user ide sent', esc(m.text), `s${c.sent.indexOf(m)}`)).join('')
      + (voicing(s) ? `<div class="ag-m user ide voicing">🎤 ${esc(voicing(s))}</div>` : '')
      + c.queued.map((m, i) => wrap('user', 'user queued', esc(m.text), `q${i}`)).join('')
      + (c.queued.length ? `<div class="ag-note">${esc(DELIVERY[c.delivery] || DELIVERY.none)}</div>` : '')
      + (c.missing ? '<div class="ag-empty">The transcript is not on this machine</div>' : '')
      + (c.error ? `<div class="ag-empty">${esc(c.error)}</div>` : '');
    if (stick) {
      box.scrollTop = box.scrollHeight;
      requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; st.downShown?.(); });   // after pictures, code took their height
    }
    st.downShown?.();
    // the copy button of a message: its text as written (markdown, not the shown HTML)
    box.onclick = (e) => {
      if (e.target.closest('.ag-wstop')) {
        ide.backend.tool('editor_show_stop', {}).catch(() => {});
        return;
      }
      const all = e.target.closest('.ag-wall');
      const w = all || e.target.closest('.ag-wbtn');
      if (w) {
        const steps = all ? c.msgs[+w.dataset.k]?.steps : [c.msgs[+w.dataset.k]?.steps?.[+w.dataset.s]].filter(Boolean);
        if (!steps?.length) return;
        box.querySelectorAll('.ag-wbtn.on').forEach((b) => b.classList.remove('on'));
        if (!all) w.classList.add('on');
        // the service shows it as the agent did - the place (a symbol found in the code index), the note, then the
        // voice (kept: the same, at once); a walk already playing stops first
        ide.backend.tool('editor_show_stop', {}).catch(() => {})
          .then(() => ide.backend.tool('editor_show', { steps: steps.map((x) => ({ ...x })), speak: true }))
          .catch((err) => ide.ui.toast(`Could not show it: ${err.message || err}`));
        return;
      }
      const v = e.target.closest('.ag-vbtn');
      if (v && !v.disabled) { ide.commands.run('viz', { id: v.dataset.viz }); return; }
      if (e.target.closest('[data-login]')) { ide.commands.run('agents.login').catch((err) => ide.ui.toast(String(err.message || err))); return; }
      const b = e.target.closest('.ag-cp');
      if (!b) return;
      const k = b.dataset.k, m = ({ q: c.queued, s: c.sent || [], m: c.msgs })[k[0]][+k.slice(1)];
      if (m) copyText(m.text).then(() => { b.innerHTML = ICON_DONE; b.classList.add('done'); b.title = 'Copied';
        setTimeout(() => { b.innerHTML = ICON_COPY; b.classList.remove('done'); b.title = 'Copy the message'; }, 1200); });
    };
    box.querySelectorAll('.ag-tools, .ag-st details').forEach((d) => d.addEventListener('toggle', () => {
      c.openTools = c.openTools || new Set();
      d.open ? c.openTools.add(d.dataset.k) : c.openTools.delete(d.dataset.k);
    }));
  }
  // ---- a call of the static analysis in the chat, deterministically from its arguments and result
  const TOOL_NAMES = { static_analyze: '🔬 Static analysis', static_show: '▶ Static scenario shown',
    static_annotate: '✎ Words of the steps', static_set_put: '⚙ Semantics set' };
  const list = (v) => (Array.isArray(v) ? v.join(', ') : v);
  function staticInputs(m) {
    const a = m.args || {};
    if (m.tool === 'static_set_put') {
      const st = a.set || {};
      const n = (x) => (Array.isArray(x) ? x.length : 0);
      return [['set', `${st.name || '?'}${a.where ? ` (${a.where})` : ''}`], ['extends', list(st.extends)],
        ['sites', (st.sites || []).map((x) => `${x.id} (${x.kind})`).join(', ')],
        ['handlers', n(st.messages?.handlers)], ['commands', n(st.commands?.apply)], ['assumptions', n(st.assumptions)],
        ['protocols', (st.protocols || []).map((x) => x.name).join(', ')]].filter((x) => x[1]);
    }
    if (m.tool === 'static_annotate') {
      const nt = a.notes || {};
      return [['scenario', a.id], ['title', nt.title], ['steps', Object.keys(nt.steps || {}).length || '']].filter((x) => x[1]);
    }
    if (m.tool === 'static_show') return [['scenario', a.id], ['voice', a.voice === false ? 'no' : 'yes'], ['language', a.lang]].filter((x) => x[1]);
    return [['scenario', a.title ? `${a.title} (${a.id})` : a.id], ['semantics', a.set], ['language', a.language],
      ['modules', list(a.modules)], ['files', list(a.files)], ['entries', list(a.entries)], ['protocol', a.protocol],
      ['from', list(a.start)], ['to', list(a.target)]].filter((x) => x[1]);
  }
  function staticResult(m, r) {
    const res = r?.result?.result ?? r?.result;
    if (!r) return '';
    if (m.tool !== 'static_analyze' || !res || typeof res !== 'object' || !res.run) {
      return `<pre>${esc(typeof res === 'string' ? res : JSON.stringify(r.result, null, 1))}</pre>`;
    }
    const s = res.stats || {};
    const inc = res.incomplete?.counts || {};
    return `<div class="k">${s.method_contexts} method contexts · graph ${s.graph_nodes} nodes / ${s.graph_edges} edges · ${s.seconds} s`
      + `${s.messages?.length ? ` · messages: ${esc(s.messages.join(', '))}` : ''}${s.commands?.length ? ` · commands: ${esc(s.commands.join(', '))}` : ''}</div>`
      + `<ol>${res.run.map((x) => `<li><span class="k">${esc(x.kind)}</span> ${esc(x.id.replace(/^[a-z]+:/, ''))} <span class="at">${esc((x.at || [])[0] || '')}</span></li>`).join('')}</ol>`
      + (res.edges?.length ? `<details><summary>order: ${res.edges.length} edges</summary><div class="k">${res.edges.map(esc).join('<br>')}</div></details>` : '')
      + (Object.keys(inc).length ? `<div class="warn">not followed: ${Object.entries(inc).map(([k, n]) => `${esc(k)} ${n}`).join(', ')}</div>` : '');
  }
  function staticCard(m, r, k, open) {
    const err = r?.error || r?.result?.status === 'failed' || r?.result?.error;
    const stt = !r ? '<span class="stt">…</span>' : err ? '<span class="stt err">✕ failed</span>' : '<span class="stt ok">✓</span>';
    const rows = staticInputs(m).map(([a, b]) => `<tr><td>${esc(a)}</td><td>${esc(String(b))}</td></tr>`).join('');
    const failed = err ? `<div class="warn">${esc(String(r.result?.error || (typeof r.result === 'string' ? r.result : '')).slice(0, 600))}</div>` : '';
    const res = r && !err ? staticResult(m, r) : '';
    const shown = m.tool === 'static_show' && !err && r?.result?.result?.id;
    const det = (key, label, body) => `<details data-k="${key}"${open?.has(key) ? ' open' : ''}><summary>${label}</summary>${body}</details>`;
    return `<div class="ag-st"><div class="hd"><b>${TOOL_NAMES[m.tool] || esc(m.tool)}</b>${stt}</div><table>${rows}</table>${failed}`
      + (shown ? `<div class="ag-viz"><button class="ag-vbtn" data-viz="${esc(r.result.result.id)}">▶ ${esc(r.result.result.id)}</button></div>` : '')
      + (res ? det(`${k}r`, m.tool === 'static_analyze' ? 'steps and order' : 'result', res) : '')
      + det(`${k}j`, 'JSON', `<pre>${esc(JSON.stringify({ args: m.args, result: r?.result }, null, 1))}</pre>`) + '</div>';
  }
  // Files: what the session's agent sent, by kind (a tab each; now its visualizations)
  async function drawFiles() {
    const el = st.files; if (!el?.isConnected) return;
    const list = el.querySelector('.list'), s = mine().sel;
    el.querySelector('.ttl').textContent = s ? (s.title || s.id) : '';
    if (!s) { list.innerHTML = '<div class="empty">Choose a session in Agents</div>'; return; }
    const k = keyOf(s);
    try {
      const r = await ide.backend.call('files', { id: s.id, child: s.child });
      if (keyOf(mine().sel) !== k) return;
      const when = (t) => (t ? new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '');
      list.innerHTML = r.visualizations.length ? r.visualizations.map((v) => `<div class="it${v.exists ? '' : ' missing'}" data-viz="${esc(v.id)}" title="${v.exists ? 'Open it in the editor\'s bottom panel' : 'not saved'}">`
        + `<span class="t">▶ ${esc(v.title || v.id)}</span><span class="d">${esc(v.id)}${v.kind ? ` · ${esc(v.kind)}` : ''}${v.steps ? ` · ${v.steps} steps` : ''} · ${esc(when(v.saved || v.ts))}${v.exists ? '' : ' · not saved'}</span></div>`).join('')
        : '<div class="empty">No visualizations from this session yet</div>';
    } catch (err) { list.innerHTML = `<div class="empty">${esc(String(err.message || err))}</div>`; }
  }
  ide.views.register('agents.files', {
    title: 'Files', area: 'right', order: 20, keep: true, description: 'what the agent of the chosen session sent: its visualizations',
    create(el) {
      el.innerHTML = '<div class="ag-files"><div class="ag-head"><span class="ag-title ttl"></span></div>'
        + '<div class="tabs"><span class="on" data-tab="viz">Visualizations</span></div><div class="list"></div></div>';
      st.files = el;
      el.querySelector('.list').onclick = (e) => {
        const it = e.target.closest('.it'); if (it && !it.classList.contains('missing')) ide.commands.run('viz', { id: it.dataset.viz });
      };
      drawFiles();
      return { shown: () => drawFiles(), dispose: () => { st.files = null; } };
    },
  });
  async function send(text, to) {
    const p = mine(), s = to ? { id: to } : p.sel;
    if (s?.draft) {
      const r = await ide.backend.call('start', { root: root(), text, mode: st.newMode || p.skills?.default_mode });
      p.sel = { id: r.id, title: r.title };
      ide.storage.set(`sel:${root()}`, p.sel);
      ide.agent.use(r.id).catch(() => {});
      await loadList(); drawChat(true);
      return r;
    }
    if (!s || s.sub) throw new Error('no session: choose one in Agents');
    const r = await ide.backend.call('send', { id: s.id, text });
    await pull();
    return r;
  }

  ide.views.register('agents.chat', {
    title: 'Chat', area: 'right', order: 10, keep: true, description: 'the chat of the agent session chosen in Agents', switcher: '4',
    create(el) {
      el.innerHTML = `<div class="ag-chat"><div class="ag-head"><span class="ag-title"></span><span class="grow"></span>
        <button class="tb stop" data-a="hush" title="Stop the agent speaking (Ctrl+Shift+.)" hidden>■</button><button class="tb" data-a="voice" title="Talk (Ctrl+R; Ctrl+Shift+R: cancel)">🎤</button></div>
        <div class="ag-mw"><div class="ag-msgs"></div><button class="ag-down" title="To the newest message" hidden><span style="font-size:15px">↓</span>To the newest</button></div><div class="ag-act"></div><div class="ag-input"><div class="ag-sk" hidden></div><textarea rows="3"></textarea><button class="ag-send" title="Send (Enter)">`
        + '<svg viewBox="0 0 16 16" width="14" height="14"><path d="M2 8h10M8 3.5 12.5 8 8 12.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>'
        + '</button></div></div>';
      st.chat = el;
      const input = el.querySelector('textarea');
      // a click in the chat (not on a button, a link, a selection of text): the caret goes to the message box
      el.addEventListener('pointerup', (e) => {
        if (input.disabled || e.button !== 0) return;
        if (e.target.closest('button, a, input, textarea, select, summary, label, [contenteditable]')) return;
        setTimeout(() => { if (!String(window.getSelection?.() || '').trim()) input.focus({ preventScroll: true }); }, 0);
      });
      const btn = el.querySelector('.ag-send');
      const fit = () => {
        input.style.height = 'auto'; input.style.height = `${Math.min(input.scrollHeight, 260)}px`;
        btn.disabled = input.disabled || !input.value.trim();
      };
      const submit = async () => {
        const t = input.value.trim();
        if (!t || input.disabled) return;
        input.value = ''; fit(); input.focus();
        try { await send(t); } catch (err) { input.value = t; fit(); ide.ui.toast(String(err.message || err)); }
      };
      // the skills: a list over the input while the message is `/name` (or after ⚡); arrows, Enter / Tab, Esc
      const pop = el.querySelector('.ag-sk');
      const sk = { items: [], i: 0, forced: false };
      const hide = () => { pop.hidden = true; sk.items = []; sk.forced = false; };
      const pick = (x) => { input.value = `/${x.name} ${input.value.replace(/^\/\S*\s?/, '')}`; hide(); fit(); input.focus(); input.setSelectionRange(input.value.length, input.value.length); };
      const showSkills = async () => {
        const m = /^\/([\w:.-]*)$/.exec(input.value);
        if (!m && !sk.forced) return hide();
        const q = (m ? m[1] : '').toLowerCase();
        const all = (await skillsOf()).skills || [];
        sk.items = all.filter((x) => x.name.toLowerCase().includes(q)).sort((a, b) => (b.name.toLowerCase().startsWith(q)) - (a.name.toLowerCase().startsWith(q)));
        if (!sk.items.length) { pop.innerHTML = '<div class="it"><span class="d">no such skill</span></div>'; pop.hidden = false; return; }
        sk.i = Math.min(sk.i, sk.items.length - 1);
        pop.innerHTML = sk.items.map((x, i) => `<div class="it${i === sk.i ? ' sel' : ''}" data-i="${i}" title="${esc(x.description)}"><span class="nm">/${esc(x.name)}</span><span class="d">${esc(x.description)}</span><span class="w">${esc(x.where)}</span></div>`).join('');
        pop.hidden = false;
        pop.querySelector('.sel')?.scrollIntoView({ block: 'nearest' });
      };
      pop.addEventListener('mousedown', (e) => { const it = e.target.closest('[data-i]'); if (it) { e.preventDefault(); pick(sk.items[+it.dataset.i]); } });
      input.addEventListener('input', () => { fit(); sk.i = 0; showSkills(); });
      input.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== input) hide(); }, 150));
      input.addEventListener('keydown', (e) => {
        if (!pop.hidden && sk.items.length) {
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { sk.i = (sk.i + (e.key === 'ArrowDown' ? 1 : -1) + sk.items.length) % sk.items.length; showSkills(); e.preventDefault(); return; }
          if (e.key === 'Enter' || e.key === 'Tab') { pick(sk.items[sk.i]); e.preventDefault(); return; }
        }
        if (e.key === 'Escape' && !pop.hidden) { hide(); e.preventDefault(); return; }
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
      });
      btn.onclick = submit;
      fit();
      el.querySelector('[data-a=voice]').onclick = () => ide.commands.run('voice');
      el.querySelector('[data-a=hush]').onclick = (e) => { e.currentTarget.hidden = true; ide.commands.run('voice.stop'); };
      drawChat(true);
      // Files: a tab beside Chat (once there it stays wherever the user puts it, or closed)
      if (!ide.storage.get('files-placed', false)) {
        ide.storage.set('files-placed', true);
        setTimeout(() => { try { if (!ide.views.isOpen('agents.files')) ide.views.show('agents.files', { focus: false, background: true, keepCollapsed: true }); } catch { /* */ } }, 0);
      }
      // ↓: back to the newest message, shown while the chat is scrolled up
      const box = el.querySelector('.ag-msgs'), down = el.querySelector('.ag-down');
      const downShown = () => { down.hidden = box.scrollTop + box.clientHeight >= box.scrollHeight - 40; };
      box.addEventListener('scroll', downShown);
      // the user scrolls up by hand: the chat stops following the agent for a while
      const up = () => { requestAnimationFrame(() => { if (box.scrollTop + box.clientHeight < box.scrollHeight - 40) st.readUp = Date.now(); }); };
      box.addEventListener('wheel', up, { passive: true });
      box.addEventListener('keydown', up);
      box.addEventListener('pointerdown', up);
      down.addEventListener('click', () => { st.readUp = 0; });
      st.downShown = downShown;
      down.onclick = () => { box.scrollTo({ top: box.scrollHeight, behavior: 'smooth' }); };
      clearInterval(st.timer);
      st.timer = setInterval(() => { if (st.chat?.offsetParent) pull(); }, 1500);
      clearInterval(st.actTimer);                      // the clocks of the progress line, every second
      st.actTimer = setInterval(() => { if (st.chat?.offsetParent && st.actOf) drawActivity(st.actOf); }, 1000);
      return { focus: () => input.focus(), shown: () => { drawChat(true); pull(); },
               dispose: () => { clearInterval(st.timer); clearInterval(st.actTimer); st.chat = null; } };
    },
  });
  ide.onDispose(() => clearInterval(st.timer));

  ide.commands.register({ id: 'agents.show', title: 'Agents: Sessions', run: () => ide.views.show('agents.sessions') });
  ide.commands.register({ id: 'agents.chat.show', title: 'Agents: Chat', run: () => ide.views.show('agents.chat') });
  ide.commands.register({
    id: 'agents.open', title: 'Agents: Open a Session', description: 'args {session, title?}: the chat of that session',
    run: (args = {}) => { if (args.session) choose({ s: { id: args.session, title: args.title || args.session, sub: false } }); },
  });
  ide.commands.register({ id: 'agents.files.show', title: 'Agents: Files (visualizations)', run: () => ide.views.show('agents.files') });
  // the sessions nspace starts run Claude Code by itself: it is signed in once, in the Terminal panel
  ide.commands.register({
    id: 'agents.login', title: 'Agents: Sign In to Claude Code',
    run: async () => {
      const r = await ide.backend.call('claude_auth', {});
      if (!r.login) return ide.ui.toast('Claude Code is not found: install it or set [agent] claude_bin');
      if (r.status?.loggedIn) ide.ui.toast(`Claude Code is signed in already (${r.status.authMethod}): signing in again`);
      await ide.commands.run('terminal.run', { cmd: r.login });
      // signed in in the Terminal panel: seen within 3 s (5 minutes at most); the last message then goes again
      for (let k = 0; k < 100; k++) {
        await new Promise((res) => setTimeout(res, 3000));
        let a;
        try { a = await ide.backend.call('claude_auth', {}); } catch { continue; }
        if (!a.status?.loggedIn) continue;
        ide.storage.set('signed_in_at', Date.now() / 1000);
        ide.ui.toast('Signed in to Claude Code: the last message goes to the agent again');
        const s = mine().sel;
        if (s?.id && !s.draft) { try { await ide.backend.call('retry_last', { id: s.id }); } catch (e) { ide.ui.toast(String(e.message || e)); } }
        drawChat(true); pull();
        return;
      }
    },
  });
  ide.commands.register({
    id: 'agents.chat.send', title: 'Agents: Send to the Chat', description: 'args {text, session?}: a message into the chosen session',
    run: async (args = {}) => {
      const text = args.text || await ide.ui.input('Message to the session', '', '');
      if (text) return send(text, args.session);
    },
  });
  ide.menus.add('View', 'agents.show');
  // the service tells: a session began or was renamed in a folder (the project's or one inside it), the agents changed
  const inside = (a, b) => { const n = (x) => String(x || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase(); return n(a) === n(b) || n(a).startsWith(`${n(b)}/`); };
  let soon = null;
  ide.backend.on('changed', (d) => {
    const r = root();
    if (!r || !(d.root ? inside(d.root, r) : d.cwd ? inside(d.cwd, r) || n2wt(d.cwd, r) : true)) return;
    clearTimeout(soon); soon = setTimeout(loadList, 200);
  });
  const n2wt = (cwd, r) => /[\\/]\.claude[\\/]worktrees[\\/]/i.test(cwd) && inside(cwd.split(/[\\/]\.claude[\\/]worktrees[\\/]/i)[0], r);
  ide.events.on('project', () => { loadList(); drawChat(true); });
  ide.events.on('speech', (sp) => {
    const b = st.chat?.querySelector('[data-a=hush]'); if (b) b.hidden = sp?.state !== 'speaking';
    // the progress line: the agent speaks, and how long is left
    st.speak = sp?.state === 'speaking' ? { until: sp.seconds ? Date.now() + sp.seconds * 1000 : 0 } : null;
    drawActivity(st.actOf);
  });
  // the progress line: what the visualization does (playing, the step, the time left)
  ide.events.on('visualizer.state', (v) => { st.viz = v || null; drawActivity(st.actOf); });
  ide.events.on('voice', (v) => {
    const was = st.voice; st.voice = v;
    if (was?.state !== v?.state) drawChat(false);
    if (v?.state === 'idle' && was && was.state !== 'idle') {
      // the message is in the inbox now: read it at once; if the session cannot get it, no waiting beeps
      pull().then(() => {
        const p = mine(), c = p.sel && p.chats.get(keyOf(p.sel));
        if (v.heard && c && (c.delivery === 'none' || c.delivery === 'restart') && c.queued?.length) ide.agent.undeliverable('The session cannot get the message now: nspace is not connected in it (see the chat)');
      }).catch(() => {});
    }
  });
}
