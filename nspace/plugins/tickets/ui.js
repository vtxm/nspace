// Tickets: the user's own board as a screen of its own (Ctrl+Alt+T toggles it with the IDE).
// Left: Tickets (the whole board), Quick filters (a flyout: choose, add, remove; a filter is the board narrowed or a
// list of tickets), Needs attention (the queue: a card per item with its reason and buttons, ⋯: to the top / to the
// bottom / seen), Ticket candidates (what plugins suggest a ticket for), "Queue a ticket" at the bottom.
// The font: [plugins.tickets] font_size; the user's size for the screen (Settings -> Appearance, Ctrl+wheel) wins.
// Right: the board - columns are statuses (the user's configuration), lanes are people (the user first, the team
// next), people chips on top filter by person. A click on a card or on a queue item opens the ticket's window.
// The data and the configuration are the backend's (nspace/plugins/tickets/__init__.py); the agent fills it.

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const AGENT = '#8b5cf6';
// CI of a ticket's pull requests: the colour of its kind (failed / running / passed; another word: muted)
const CI_COLOR = { failed: '#ef4444', running: '#f59e0b', passed: '#22c55e' };
const CI_MARK = { failed: '✕', running: '◷', passed: '✓' };
const ciChip = (ci, title = '') => (ci ? `<span class="tk-chip tk-ci" style="--c:${CI_COLOR[ci.kind] || 'var(--mut)'}" title="${esc(title || `CI: ${(ci.prs || []).map((p) => `${p.id} ${p.state}`).join(', ')}`)}">${CI_MARK[ci.kind] || '●'} CI ${esc(ci.state)}</span>` : '');
const FIELDS = ['status', 'substatus', 'sources', 'assignee', 'type', 'priority', 'component', 'epic', 'tracker', 'autofix', 'mine'];
// what a quick filter may group by (or any data.<name>): the board's lanes, the list's sections
const GROUPS = [['', 'nothing (the board: by person)'], ['assignee', 'Assignee'], ['status', 'Status'], ['column', 'Column'],
  ['substatus', 'Sub-status'], ['priority', 'Priority'], ['type', 'Type'], ['component', 'Component'], ['epic', 'Epic'], ['tracker', 'Tracker']];
const groupOptions = (cur) => {
  const list = GROUPS.some(([k]) => k === (cur || '')) ? GROUPS : [...GROUPS, [cur, cur]];
  return list.map(([k, t]) => `<option value="${esc(k)}" ${k === (cur || '') ? 'selected' : ''}>${esc(t)}</option>`).join('') + '<option value="?">data.… (a field of the tracker)</option>';
};
const REVIEW = { approved: '✓ approved', changes_requested: '✗ changes', commented: 'commented', pending: 'pending', dismissed: 'dismissed' };
const EVENTS = { set: 'sub-status', renew: 'renewed', queued: 'into Needs attention', seen: 'seen', left: 'left Needs attention' };
const subTitle = (t, id) => (id ? t.substatuses.find((x) => x.id === id)?.title || id : '—');
const OPS = { eq: '=', ne: '≠', in: 'in', contains: 'contains', empty: 'is empty', set: 'is set' };

const CSS = `
.tk { display: flex; flex: 1; min-width: 0; min-height: 0; color: var(--fg); --line: color-mix(in srgb, var(--fg) 24%, var(--bg)); }
.tk button { font: inherit; }
.tk-side { width: 21em; flex: none; display: flex; flex-direction: column; background: var(--panel);
  border-right: 1px solid var(--border); min-height: 0; }
.tk-nav { padding: 8px 6px 4px; display: flex; flex-direction: column; gap: 2px; }
.tk-nav .it { display: flex; align-items: center; gap: 8px; padding: 6px 10px; border-radius: 6px; cursor: pointer; color: var(--fg2); }
.tk-nav .it:hover { background: var(--hover); }
.tk-nav .it.on { background: var(--sel); color: var(--selfg, var(--fg2)); }
.tk-nav .it.main { font-weight: 600; font-size: 1.08em; }
.tk-nav .it .ic { width: 1.2em; text-align: center; opacity: .8; }
.tk-nav .it .grow { flex: 1; }
.tk-nav .cur { margin: 2px 10px 0 38px; display: inline-flex; gap: 6px; align-items: center; color: var(--acc); font-size: .92em; }
.tk-nav .cur span { cursor: pointer; color: var(--mut); }
.tk-sec { display: flex; align-items: center; gap: 8px; padding: 12px 16px 6px; color: var(--mut); text-transform: uppercase;
  font-size: .82em; letter-spacing: .04em; border-top: 1px solid var(--border); margin-top: 6px; }
.tk-sec .n { background: var(--acc); color: #fff; border-radius: 10px; padding: 0 7px; font-size: .95em; letter-spacing: 0; }
.tk-sec .n.zero { background: var(--bg3); color: var(--mut); }
.tk-sbody { flex: 1; overflow: auto; min-height: 0; }
.tk-sec.fold { cursor: pointer; user-select: none; }
.tk-sec .tw { width: 1em; }
.tk-queue { padding: 2px 8px 8px; display: flex; flex-direction: column; gap: 6px; }
.tk-q { position: relative; background: var(--bg2); border: 1px solid var(--line); border-radius: 8px; padding: 8px 30px 8px 10px;
  cursor: pointer; line-height: 1.35; }
.tk-q.cand { border-left: 3px solid #0ea5e9; }
.tk .kb { outline: 2px solid var(--acc); outline-offset: -2px; }
.tk-q .src { color: var(--mut); font-size: .88em; margin-top: 2px; }
.tk-q:hover { border-color: var(--acc); }
.tk-q .h { font-weight: 600; color: var(--fg2); overflow: hidden; text-overflow: ellipsis; display: -webkit-box;
  -webkit-line-clamp: 2; -webkit-box-orient: vertical; }
.tk-q .h .k { color: var(--acc); margin-right: 4px; }
.tk-q .r { color: var(--fg); margin-top: 2px; font-size: .95em; }
.tk-q .more { position: absolute; top: 4px; right: 4px; width: 22px; height: 22px; border: 0; background: transparent; color: var(--mut);
  border-radius: 4px; cursor: pointer; line-height: 1; }
.tk-q .more:hover { background: var(--bg3); color: var(--fg2); }
.tk-empty { color: var(--mut); padding: 8px 10px; line-height: 1.5; }
.tk-acts { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
.tk-act { border: 1px solid var(--c, var(--line)); color: var(--fg2); background: color-mix(in srgb, var(--c, var(--bg3)) 22%, transparent);
  border-radius: 5px; padding: 1px 8px; cursor: pointer; font-size: .9em; white-space: nowrap; }
.tk-act:hover { background: color-mix(in srgb, var(--c, var(--bg3)) 45%, transparent); }
/* everything that goes to the agent is violet */
.tk-agent-btn { background: ${AGENT}; border: 1px solid ${AGENT}; color: #fff; border-radius: 6px; padding: 4px 14px; cursor: pointer; font-weight: 600; }
.tk-agent-btn:hover { background: color-mix(in srgb, ${AGENT} 85%, #fff); }
.tk-agent-btn:disabled { opacity: .5; cursor: default; }
.tk-agent { border: 1px solid color-mix(in srgb, ${AGENT} 55%, transparent); background: color-mix(in srgb, ${AGENT} 7%, transparent);
  border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 10px; }
.tk-agent > .hd { color: color-mix(in srgb, ${AGENT} 70%, var(--fg2)); font-weight: 600; display: flex; align-items: center; gap: 8px; }
.tk-switch { display: inline-flex; align-items: center; gap: 10px; cursor: pointer; user-select: none; }
.tk-switch .tr { width: 2.6em; height: 1.4em; border-radius: 999px; background: var(--bg3); border: 1px solid var(--line); position: relative;
  transition: background .15s; flex: none; }
.tk-switch .tr::after { content: ''; position: absolute; top: .12em; left: .14em; width: 1.05em; height: 1.05em; border-radius: 50%;
  background: var(--fg); transition: left .15s; }
.tk-switch.on .tr { background: ${AGENT}; border-color: ${AGENT}; }
.tk-switch.on .tr::after { left: 1.38em; background: #fff; }
.tk-switch .sub { color: var(--mut); font-size: .92em; }
.tk-add { margin: 8px auto 12px; border: 1px solid var(--line); background: var(--bg3); color: var(--fg2); border-radius: 999px;
  padding: 4px 16px; cursor: pointer; font-size: .9em; }
.tk-add:hover { border-color: var(--acc); }

.tk-main { flex: 1; min-width: 0; display: flex; flex-direction: column; min-height: 0; }
.tk-top { display: flex; align-items: center; gap: 10px; padding: 8px 14px; border-bottom: 1px solid var(--border); flex-wrap: wrap; }
.tk-top h2 { margin: 0; font-size: 1.25em; font-weight: 600; color: var(--fg2); }
.tk-top .grow { flex: 1; }
.tk-people { display: flex; gap: 4px; flex-wrap: wrap; }
.tk-person { display: inline-flex; align-items: center; gap: 6px; border: 1px solid var(--border); border-radius: 999px;
  padding: 1px 10px 1px 2px; cursor: pointer; background: var(--bg2); color: var(--fg); }
.tk-person:hover { border-color: var(--acc); }
.tk-person.on { background: var(--acc); border-color: var(--acc); color: #fff; }
.tk-av { width: 1.6em; height: 1.6em; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center;
  font-size: .78em; font-weight: 600; color: #fff; flex: none; }
.tk-person .c { color: inherit; opacity: .7; font-size: .9em; }
.tk-board { flex: 1; overflow: auto; min-height: 0; }
.tk-grid { --tk-col: 18em; min-width: max-content; padding: 0 10px 12px; }
/* the column titles and every person's frame share the columns: the same template, the same side spacing */
.tk-cols { display: grid; position: sticky; top: 0; z-index: 2; background: var(--bg); padding: 0 9px; }
.tk-colh { padding: 8px 8px 6px; color: var(--mut); text-transform: uppercase;
  font-size: .82em; letter-spacing: .04em; border-bottom: 2px solid var(--c, var(--border)); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; min-width: 0; }
.tk-colh .n { margin-left: 6px; color: var(--fg); }
.tk-lanebox { border: 1px solid var(--line); border-radius: 10px; margin-top: 10px; padding: 0 8px 8px;
  background: color-mix(in srgb, var(--bg2) 35%, transparent); }
.tk-lanebox.me { border-color: color-mix(in srgb, var(--acc) 55%, var(--line)); }
.tk-lane { display: flex; align-items: center; gap: 8px; padding: 9px 4px 7px; color: var(--fg2); font-weight: 600;
  position: sticky; left: 0; cursor: pointer; user-select: none; width: max-content; }
.tk-lane .c { color: var(--mut); font-weight: 400; }
.tk-lane .tw { color: var(--mut); width: 1em; }
.tk-lanebox.folded { padding-bottom: 0; }
.tk-lanegrid { display: grid; border-top: 1px solid color-mix(in srgb, var(--fg) 10%, transparent); padding-top: 8px; }
.tk-cell { padding: 0 4px; display: flex; flex-direction: column; gap: 6px; min-width: 0;
  border-right: 1px dashed color-mix(in srgb, var(--fg) 10%, transparent); }
.tk-cell:last-child { border-right: 0; }
.tk-card { background: var(--bg2); border: 1px solid var(--line); border-left: 3px solid var(--sub, var(--line)); border-radius: 6px;
  padding: 7px 9px; cursor: pointer; line-height: 1.35; overflow-wrap: anywhere; min-width: 0; }
.tk-card:hover { border-color: var(--acc); border-left-color: var(--sub, var(--acc)); }
/* a list (a list filter, the candidates): as wide as the space it has, whatever the board's column width */
.tk-list { display: flex; flex-direction: column; gap: 6px; padding: 10px 14px 16px; width: 100%; box-sizing: border-box; }
.tk-group { display: flex; flex-direction: column; gap: 6px; }
.tk-group + .tk-group { margin-top: 18px; }
.tk-gh { display: flex; align-items: baseline; gap: 8px; color: var(--fg2); font-weight: 600; font-size: 1.05em;
  padding: 0 2px 4px; border-bottom: 1px solid var(--line); }
.tk-gh .c { color: var(--mut); font-weight: 400; font-size: .9em; }
.tk-lanebox.group + .tk-lanebox.group { margin-top: 18px; }
.tk-top select.tk-gb { font: inherit; color: var(--fg2); background: var(--bg2); border: 1px solid var(--border); border-radius: 4px; padding: 2px 4px; }
.tk-li { display: grid; grid-template-columns: 7em minmax(0, 1fr) auto; gap: 4px 14px; align-items: center; background: var(--bg2);
  border: 1px solid var(--line); border-left: 3px solid var(--sub, var(--line)); border-radius: 8px; padding: 8px 12px; cursor: pointer; }
.tk-li:hover { border-color: var(--acc); border-left-color: var(--sub, var(--acc)); }
.tk-li .k { color: var(--acc); font-weight: 600; }
.tk-li .t { color: var(--fg2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tk-li .who { display: inline-flex; align-items: center; gap: 6px; color: var(--mut); white-space: nowrap; }
.tk-li .meta { grid-column: 2 / 4; display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
.tk-li .st { color: var(--fg); font-size: .9em; margin-right: 4px; }
.tk-li.cand { grid-template-columns: minmax(0, 1fr) auto; border-left-color: #0ea5e9; }
.tk-li.cand .meta { grid-column: 1 / 3; color: var(--mut); }
.tk-li .more { border: 0; background: transparent; color: var(--mut); cursor: pointer; border-radius: 4px; padding: 0 6px; }
.tk-li .more:hover { background: var(--bg3); color: var(--fg2); }
.tk-nav .it .n { background: var(--bg3); color: var(--fg); border-radius: 10px; padding: 0 7px; font-size: .85em; }
.tk-nav .it .n.hot { background: #0ea5e9; color: #fff; }
.tk-card .k { color: var(--acc); font-size: .9em; display: flex; gap: 6px; align-items: center; }
.tk-card .k .grow { flex: 1; }
.tk-card .k .fl { color: ${AGENT}; }
.tk-card .k .q { color: #f59e0b; }
.tk-card .t { color: var(--fg2); margin: 2px 0 4px; }
.tk-chips { display: flex; flex-wrap: wrap; gap: 4px; }
.tk-chip { border-radius: 4px; padding: 0 6px; font-size: .86em; background: color-mix(in srgb, var(--c, var(--mut)) 24%, transparent);
  color: var(--fg2); border: 1px solid color-mix(in srgb, var(--c, var(--mut)) 50%, transparent); white-space: nowrap; }
.tk-hint { padding: 30px; color: var(--fg); line-height: 1.6; max-width: 60em; }
.tk-hint code { background: var(--bg3); padding: 0 4px; border-radius: 3px; }

.tk-fly { position: absolute; z-index: 20; width: 22em; background: var(--bg2); border: 1px solid var(--line);
  border-radius: 8px; box-shadow: 0 8px 28px rgba(0,0,0,.35); padding: 6px; display: flex; flex-direction: column; gap: 2px; }
.tk-fly .it { display: flex; align-items: center; gap: 8px; padding: 5px 8px; border-radius: 5px; cursor: pointer; }
.tk-fly .it:hover { background: var(--hover); }
.tk-fly .it.on { color: var(--acc); }
.tk-fly .it .grow { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tk-fly .it .x { color: var(--mut); visibility: hidden; padding: 0 4px; }
.tk-fly .it:hover .x { visibility: visible; }
.tk-fly .it .kind { color: var(--mut); font-size: .85em; }
.tk-fly .sep { height: 1px; background: var(--border); margin: 4px 0; }

.tk-modal-bg { position: absolute; inset: 0; z-index: 30; background: rgba(0,0,0,.35); display: flex; align-items: flex-start;
  justify-content: center; padding: 4vh 0 3vh; box-sizing: border-box; }
.tk-modal { background: var(--bg); border: 1px solid var(--line); border-radius: 10px; box-shadow: 0 16px 48px rgba(0,0,0,.45);
  width: min(56em, 92%); max-height: 100%; display: flex; flex-direction: column; min-height: 0; }
.tk-modal.big { width: min(72em, 94%); height: 100%; }
.tk-modal.small { width: min(30em, 92%); }
.tk-tabs { display: flex; gap: 2px; padding: 0 16px; border-bottom: 1px solid var(--border); }
.tk-tab { padding: 7px 14px; cursor: pointer; color: var(--mut); border-bottom: 2px solid transparent; margin-bottom: -1px; }
.tk-tab:hover { color: var(--fg2); }
.tk-tab.on { color: var(--fg2); border-bottom-color: var(--acc); }
.tk-tab .n { color: var(--mut); margin-left: 4px; }
.tk-pane { display: none; }
.tk-pane.on { display: flex; flex-direction: column; gap: 12px; }
.tk-pane.md-pane.on { display: block; }
.tk-mb.fill { flex: 1; }
.tk-mh { display: flex; align-items: flex-start; gap: 10px; padding: 14px 16px 10px; border-bottom: 1px solid var(--border); }
.tk-mh .k { color: var(--acc); font-weight: 600; white-space: nowrap; }
.tk-mh .t { font-size: 1.15em; color: var(--fg2); font-weight: 600; flex: 1; }
.tk-mh .x { border: 0; background: transparent; color: var(--mut); cursor: pointer; font-size: 1.2em; }
.tk-mb { overflow: auto; padding: 12px 16px 16px; display: flex; flex-direction: column; gap: 12px; }
.tk-kv { display: grid; grid-template-columns: 8em 1fr; gap: 7px 12px; align-items: baseline; }
.tk-kv > .l { color: var(--mut); }
.tk-kv a, .tk-link { color: var(--acc); text-decoration: none; cursor: pointer; }
.tk-kv a:hover, .tk-link:hover { text-decoration: underline; }
.tk-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.tk-qitem { display: flex; align-items: center; gap: 10px; background: color-mix(in srgb, #f59e0b 12%, transparent);
  border: 1px solid color-mix(in srgb, #f59e0b 45%, transparent); border-radius: 8px; padding: 8px 10px; }
.tk-qitem .r { flex: 1; }
.tk-modal select, .tk-modal input[type=text], .tk-revs { display: flex; flex-wrap: wrap; gap: 4px 6px; }
.tk-rev { background: var(--bg2); border: 1px solid var(--line); border-radius: 10px; padding: 0 8px; }
.tk-rev.me { border-color: var(--acc); }
.tk-rev .st { color: var(--mut); font-size: .9em; } .tk-rev .st.approved { color: #4ade80; } .tk-rev .st.changes_requested { color: #f87171; }
.tk-q .more-r { color: var(--mut); font-size: .9em; margin-top: 2px; }
.tk-modal textarea { background: var(--bg2); color: var(--fg); border: 1px solid var(--border);
  border-radius: 5px; padding: 4px 6px; font: inherit; }
.tk-modal textarea { width: 100%; box-sizing: border-box; resize: vertical; min-height: 4em; }
.tk-form { display: flex; flex-direction: column; gap: 8px; }
.tk-form label { color: var(--mut); font-size: .92em; }
.tk-form input[type=text] { width: 100%; box-sizing: border-box; }
.tk-foot { display: flex; justify-content: flex-end; gap: 8px; padding: 10px 16px; border-top: 1px solid var(--border); }
.tk-foot .btn.danger { color: #e5534b; }
.tk-foot .btn.danger:hover { border-color: #e5534b; }
.tk-rule { display: grid; grid-template-columns: 1fr auto 1fr auto; gap: 6px; align-items: center; }
.tk-desc { border: 1px solid var(--border); border-radius: 8px; }
.tk-desc > summary { padding: 6px 10px; cursor: pointer; color: var(--fg2); }
.tk-md { padding: 4px 14px 10px; line-height: 1.55; overflow-wrap: anywhere; }
.tk-pane.md-pane .tk-md { padding: 0 4px 10px; max-width: 60em; }
.tk-md table { border-collapse: collapse; }
.tk-md td, .tk-md th { border: 1px solid var(--line); padding: 2px 6px; }
.tk-md pre { background: var(--bg2); padding: 8px; border-radius: 5px; overflow: auto; font: var(--ed-size)/var(--ed-lh) var(--ed-font); }
.tk-md code { background: var(--bg3); padding: 0 3px; border-radius: 3px; font-family: var(--ed-font); }
.tk-md pre code { background: none; padding: 0; }
.tk-md h1, .tk-md h2, .tk-md h3 { color: var(--fg2); margin: .8em 0 .3em; font-size: 1.1em; }
.tk-hrow { padding: 2px 0; }
.tk-sess { display: flex; align-items: center; gap: 8px; }
.tk-sess .grow { flex: 1; }
.tk-af { margin: 6px 0 0 3.4em; display: flex; flex-direction: column; gap: 6px; font-size: .92em; }
.tk-af select { margin-left: 6px; }
.tk-aflog { display: flex; flex-direction: column; gap: 3px; max-height: 9em; overflow: auto; }
.tk-sess .tk-open { border: 1px solid var(--line); border-radius: 5px; padding: 0 7px; font-size: .9em; white-space: nowrap; cursor: pointer; }
.tk-sess .tk-open:hover { border-color: var(--acc); }
.tk-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--mut); flex: none; }
.tk-dot.on { background: #22c55e; }
.tk-toggle { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
.tk-cand-meta { display: flex; flex-wrap: wrap; gap: 6px 14px; color: var(--mut); }
`;

// a small markdown: headings, lists, code, quotes, bold, italic, links (everything escaped first)
function md(text) {
  const inline = (s) => esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
    .replace(/(^|[^*])\*([^*]+)\*/g, '$1<i>$2</i>')
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a class="tk-link" data-url="$2">$1</a>');
  const out = [];
  let list = null, code = null;
  const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
  for (const line of String(text || '').replace(/\r/g, '').split('\n')) {
    if (code !== null) {
      if (/^```/.test(line)) { out.push(`<pre><code>${esc(code)}</code></pre>`); code = null; } else code += `${line}\n`;
      continue;
    }
    if (/^```/.test(line)) { close(); code = ''; continue; }
    let m;
    if ((m = /^(#{1,6})\s+(.*)/.exec(line))) { close(); out.push(`<h${Math.min(m[1].length, 3)}>${inline(m[2])}</h${Math.min(m[1].length, 3)}>`); }
    else if ((m = /^\s*[-*+]\s+(.*)/.exec(line))) { if (list !== 'ul') { close(); out.push('<ul>'); list = 'ul'; } out.push(`<li>${inline(m[1])}</li>`); }
    else if ((m = /^\s*\d+[.)]\s+(.*)/.exec(line))) { if (list !== 'ol') { close(); out.push('<ol>'); list = 'ol'; } out.push(`<li>${inline(m[1])}</li>`); }
    else if ((m = /^>\s?(.*)/.exec(line))) { close(); out.push(`<blockquote>${inline(m[1])}</blockquote>`); }
    else if (!line.trim()) { close(); }
    else { close(); out.push(`<p>${inline(line)}</p>`); }
  }
  if (code !== null) out.push(`<pre><code>${esc(code)}</code></pre>`);
  close();
  return out.join('');
}

const hue = (s) => { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
const initials = (n) => String(n || '?').split(/[\s._@-]+/).filter(Boolean).slice(0, 2).map((x) => x[0].toUpperCase()).join('') || '?';
const avatar = (p) => `<span class="tk-av" style="background:hsl(${hue(p.id || p.name)} 45% 42%)">${esc(initials(p.name))}</span>`;
const ago = (t) => { if (!t) return ''; const s = Date.now() / 1000 - t; return s < 90 ? 'now' : s < 5400 ? `${Math.round(s / 60)}m` : s < 129600 ? `${Math.round(s / 3600)}h` : `${Math.round(s / 86400)}d`; };
const toAgent = (a) => a.kind === 'agent' || (!a.kind && a.text && !a.url && !a.command && !a.tool);
const actBtn = (a, extra = '') => `<button class="tk-act" style="--c:${esc(a.color || (toAgent(a) ? AGENT : 'var(--line)'))}" ${extra} title="${esc(toAgent(a) ? 'to the agent' : a.kind || '')}">${esc(a.title)}</button>`;

export function activate(ide) {
  const style = document.createElement('style');
  style.textContent = CSS;
  document.head.appendChild(style);
  ide.onDispose(() => style.remove());

  const st = { kbd: null, board: null, filter: ide.storage.get('filter', null), person: ide.storage.get('person', null),
               folded: new Set(ide.storage.get('folded', [])), root: null, modal: null, open: null, timer: null,
               tab: 'overview', section: ide.storage.get('section', 'board') };   // section: board | cands
  const call = (m, a) => ide.backend.call(m, a);
  const fail = (e) => ide.ui.toast(`Tickets: ${e?.message || e}`);

  // ------------------------------------------------------------------ data
  let loading = null;
  async function load() {
    if (loading) return loading;
    loading = (async () => {
      try {
        st.board = await call('board', { filter: st.filter, person: st.person });
        if (st.filter && !st.board.filters.some((f) => f.id === st.filter)) { st.filter = null; ide.storage.set('filter', null); }
        draw();
      } catch (e) { fail(e); } finally { loading = null; }
    })();
    return loading;
  }
  let soon = null;
  const reload = () => { clearTimeout(soon); soon = setTimeout(() => {
    if (st.root) load();
    if (st.open?.startsWith('cand:')) openCandidate(+st.open.slice(5), true); else if (st.open) openTicket(st.open, true);
  }, 150); };

  // ------------------------------------------------------------------ drawing
  function draw() {
    if (!st.root || !st.board) return;
    drawSide();
    drawMain();
  }

  function drawSide() {
    const b = st.board, side = st.root.querySelector('.tk-side');
    const f = b.filters.find((x) => x.id === st.filter);
    const cands = b.candidates || [];
    const sec = (id, title, n) => `<div class="tk-sec fold" data-fold="${id}"><span class="tw">${st.folded.has(`side:${id}`) ? '›' : '⌄'}</span>${title}
      <span class="n ${n ? '' : 'zero'}">${n}</span></div>`;
    const keepScroll = side.querySelector('.tk-sbody')?.scrollTop || 0;
    side.innerHTML = `
      <div class="tk-nav">
        <div class="it main ${!st.filter && st.section !== 'cands' ? 'on' : ''}" data-nav="all"><span class="ic">▦</span><span class="grow">Tickets</span></div>
        <div class="it ${st.filter && st.section !== 'cands' ? 'on' : ''}" data-nav="filters"><span class="ic">⚲</span><span class="grow">Quick filters</span><span class="mut">›</span></div>
        ${f ? `<div class="cur">${f.view === 'list' ? '☰ ' : ''}${esc(f.title)} <span data-nav="clear" title="Show every ticket">✕</span></div>` : ''}
        <div class="it ${st.section === 'cands' ? 'on' : ''}" data-nav="cands"><span class="ic">✧</span><span class="grow">Ticket candidates</span>
          ${cands.length ? `<span class="n hot">${cands.length}</span>` : ''}</div>
      </div>
      <div class="tk-sbody">
        ${sec('queue', 'Needs attention', b.queue.length)}
        ${st.folded.has('side:queue') ? '' : `<div class="tk-queue">${b.queue.length ? b.queue.map((q) => `
          <div class="tk-q" data-q="${q.id}" data-key="${esc(q.ticket_key)}">
            <div class="h"><span class="k">${esc(q.ticket_key)}</span>${esc(q.title || '')}</div>
            <div class="r">${q.kind === 'substatus' && q.substatus_title ? `<span class="tk-chip" style="--c:${esc(q.substatus_color || AGENT)}">${esc(q.substatus_title)}</span> ` : ''}${esc(q.reason !== q.substatus_title ? q.reason : '')}</div>
            ${q.count > 1 ? `<div class="more-r" title="${esc(q.reasons.slice(1).join('\n'))}">+ ${q.count - 1} more reason${q.count > 2 ? 's' : ''}: in the ticket</div>` : ''}
            ${(q.actions || []).length ? `<div class="tk-acts">${q.actions.map((a, i) => actBtn(a, `data-qa="${i}"`)).join('')}</div>` : ''}
            <button class="more" data-more="${q.id}" title="Move, mark as seen">⋯</button>
          </div>`).join('') : '<div class="tk-empty">Nothing needs your reaction</div>'}</div>`}
      </div>
      <button class="tk-add" data-nav="queue-add">＋ Queue a ticket</button>`;
    side.querySelector('.tk-sbody').scrollTop = keepScroll;
    markKbd();
  }

  // W: the main menu (Tickets, Quick filters, Ticket candidates); Q: the queue (Needs attention) - keys of the board itself.
  // Then Up/Down move the mark, Enter takes it (as a click), Tab goes to the other one, Esc leaves.
  function kbdItems(where) {
    if (!st.root) return [];
    return [...st.root.querySelectorAll(where === 'nav' ? '.tk-nav .it[data-nav]' : '.tk-queue .tk-q, .tk-side .tk-add')];
  }
  function kbd(where) {
    if (where === 'queue' && st.folded.has('side:queue')) { st.folded.delete('side:queue'); ide.storage.set('folded', [...st.folded]); drawSide(); }
    const items = kbdItems(where);
    const on = where === 'nav' ? items.findIndex((x) => x.classList.contains('on')) : 0;
    st.kbd = { where, i: Math.max(0, on) };
    markKbd();
    st.root?.focus({ preventScroll: true });
  }
  function markKbd() {
    if (!st.root) return;
    st.root.querySelectorAll('.kb').forEach((x) => x.classList.remove('kb'));
    if (!st.kbd) return;
    const items = kbdItems(st.kbd.where);
    if (!items.length) return;
    st.kbd.i = Math.min(Math.max(0, st.kbd.i), items.length - 1);
    items[st.kbd.i].classList.add('kb');
    items[st.kbd.i].scrollIntoView({ block: 'nearest' });
  }
  function kbdKey(e) {
    if (st.modal || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey && !st.kbd) return;
    // W: the main menu, Q: the queue - right on the board too (as after Ctrl+Q), by the key's place: any layout
    if ((e.code === 'KeyW' || e.code === 'KeyQ') && !e.target.closest('input, textarea, select, [contenteditable]')) {
      e.preventDefault(); e.stopPropagation();
      return kbd(e.code === 'KeyW' ? 'nav' : 'queue');
    }
    if (!st.kbd) return;
    const items = kbdItems(st.kbd.where);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') st.kbd.i += e.key === 'ArrowDown' ? 1 : -1;
    else if (e.key === 'Home' || e.key === 'End') st.kbd.i = e.key === 'Home' ? 0 : items.length - 1;
    else if (e.key === 'Tab') return (e.preventDefault(), e.stopPropagation(), kbd(st.kbd.where === 'nav' ? 'queue' : 'nav'));
    else if (e.key === 'Escape') { st.kbd = null; markKbd(); }
    else if (e.key === 'Enter') {
      const it = items[st.kbd.i];
      if (st.kbd.where === 'nav') st.kbd = null;          // a menu item: done with the menu
      markKbd();
      it?.click();
    } else return;
    e.preventDefault(); e.stopPropagation();
    markKbd();
  }

  function cardHtml(c) {
    const sub = b().substatuses.find((x) => x.id === c.substatus);
    const chips = [
      sub ? `<span class="tk-chip" style="--c:${esc(sub.color || AGENT)}">${esc(sub.title)}</span>` : '',
      ciChip(c.ci),
      ...(c.fields || []).map((f) => `<span class="tk-chip" style="--c:${esc(f.color || 'var(--mut)')}" title="${esc(f.title)}">${esc(f.value)}</span>`),
    ].join('');
    return `<div class="tk-card" data-key="${esc(c.key)}" style="${sub?.color ? `--sub:${esc(sub.color)}` : ''}" title="${esc(c.reason)}">
      <div class="k"><span>${esc(c.key)}</span><span class="grow"></span>
        ${c.queued?.length ? '<span class="q" title="Needs attention">●</span>' : ''}${c.autofix ? '<span class="fl" title="Auto-fix">⚙</span>' : ''}</div>
      <div class="t">${esc(c.title || '(not loaded from the tracker yet)')}</div>
      ${chips ? `<div class="tk-chips">${chips}</div>` : ''}
      ${(c.actions || []).length ? `<div class="tk-acts">${c.actions.map((a) => actBtn(a, `data-act="${esc(a.id)}"`)).join('')}</div>` : ''}
    </div>`;
  }
  const b = () => st.board;
  // a ticket of a list filter: one row - key, title, who; the status, sub-status and the fields under it
  function listHtml(c) {
    const sub = b().substatuses.find((x) => x.id === c.substatus);
    return `<div class="tk-li" data-key="${esc(c.key)}" style="${sub?.color ? `--sub:${esc(sub.color)}` : ''}" title="${esc(c.reason)}">
      <span class="k">${esc(c.key)}</span><span class="t">${esc(c.title || '(not loaded from the tracker yet)')}</span>
      <span class="who">${c.queued?.length ? '<span style="color:#f59e0b" title="Needs attention">●</span>' : ''}${c.autofix ? `<span style="color:${AGENT}" title="Auto-fix">⚙</span>` : ''}${avatar({ id: c.assignee, name: c.assignee_name || c.assignee || '?' })}${esc(c.lane_me ? 'You' : c.assignee_name || 'Unassigned')}</span>
      <span class="meta"><span class="st">${esc(c.status || 'no status')}</span>
        ${sub ? `<span class="tk-chip" style="--c:${esc(sub.color || AGENT)}">${esc(sub.title)}</span>` : ''}
        ${ciChip(c.ci)}
        ${(c.fields || []).map((x) => `<span class="tk-chip" style="--c:${esc(x.color || 'var(--mut)')}" title="${esc(x.title)}">${esc(x.value)}</span>`).join('')}
        ${(c.actions || []).map((a) => actBtn(a, `data-act="${esc(a.id)}"`)).join('')}</span>
    </div>`;
  }

  function drawMain() {
    const bd = b(), main = st.root.querySelector('.tk-main');
    const f = bd.filters.find((x) => x.id === st.filter);
    const cols = bd.columns;
    const count = (cid) => bd.lanes.reduce((n, l) => n + l.tickets.filter((t) => t.column === cid).length, 0);
    const total = bd.lanes.reduce((n, l) => n + l.tickets.length, 0);
    let body;
    const cands = bd.candidates || [];
    if (st.section === 'cands') {
      body = cands.length ? `<div class="tk-list">${cands.map((c) => `<div class="tk-li cand" data-cand="${c.id}">
          <span class="t"><b>${esc(c.title)}</b></span><button class="more" data-cmore="${c.id}" title="Open, remove">⋯</button>
          <span class="meta">${esc([c.source && `from ${c.source}`, c.project, `${ago(c.updated_at)} ago`].filter(Boolean).join(' · '))}</span>
        </div>`).join('')}</div>`
        : '<div class="tk-hint">No ticket candidates. Plugins put here what may deserve a ticket: an alert, a red nightly build, a message in a chat (<code>tickets_candidate_add</code>).</div>';
    } else if (bd.view === 'list') {
      // grouped: each group under its name, a gap between them
      body = !bd.list?.length ? '<div class="tk-hint">No tickets for this filter.</div>'
        : bd.groups ? `<div class="tk-list">${bd.groups.map((g) => `<div class="tk-group"><div class="tk-gh">${esc(g.title)}<span class="c">${g.tickets.length}</span></div>
            ${g.tickets.map(listHtml).join('')}</div>`).join('')}</div>`
        : `<div class="tk-list">${bd.list.map(listHtml).join('')}</div>`;
    } else if (!cols.length || !total) {
      body = `<div class="tk-hint">${st.filter || st.person ? 'No tickets for this filter.' : `
        <b>No tickets on the board yet.</b><br>
        The board shows the tickets that are yours: assigned to you, linked to your agent sessions (a ticket key in the
        session's name), queued, or tracked by a collector. Ask your agent to set it up for your tracker, e.g.
        <code>/nspace-tickets connect my Jira and fill the board</code>: it writes the collector, the columns, the
        sub-statuses and the card fields.`}</div>`;
    } else {
      // each person in a frame of their own; the frames and the column titles share one column template
      // a column per status of the tracker, each of one fixed width: not stretched by a wide window, not pushed
      // apart by a long word of a card; more than fit - the board scrolls sideways (the titles with it)
      const grid = `grid-template-columns: repeat(${cols.length}, var(--tk-col))`;
      body = `<div class="tk-grid">
        <div class="tk-cols" style="${grid}">${cols.map((c) => `<div class="tk-colh" style="${c.color ? `--c:${esc(c.color)}` : ''}">${esc(c.title)}<span class="n">${count(c.id)}</span></div>`).join('')}</div>
        ${bd.lanes.map((l) => {
          const folded = st.folded.has(l.id);
          return `<div class="tk-lanebox ${l.me ? 'me' : ''} ${l.group ? 'group' : ''} ${folded ? 'folded' : ''}">
            <div class="tk-lane" data-lane="${esc(l.id)}"><span class="tw">${folded ? '›' : '⌄'}</span>${l.group ? '' : avatar(l)}${esc(l.me ? `${l.name} (you)` : l.name)}<span class="c">${l.tickets.length}</span></div>
            ${folded ? '' : `<div class="tk-lanegrid" style="${grid}">${cols.map((c) => `<div class="tk-cell">${l.tickets.filter((t) => t.column === c.id).map(cardHtml).join('')}</div>`).join('')}</div>`}
          </div>`;
        }).join('')}
      </div>`;
    }
    main.innerHTML = `
      <div class="tk-top">
        <h2>${esc(st.section === 'cands' ? 'Ticket candidates' : f ? f.title : 'Tickets')}</h2>${st.section === 'cands' ? `<span class="mut">${cands.length}</span>` : bd.view === 'list' ? `<span class="mut">${bd.list?.length || 0} tickets</span>` : ''}
        <div class="tk-people">${st.section !== 'cands' && (bd.people.length > 1 || st.person) ? bd.people.map((p) => `
          <span class="tk-person ${st.person === p.id ? 'on' : ''}" data-person="${esc(p.id)}" title="Only ${esc(p.name)}'s tickets">${avatar(p)}${esc(p.me ? 'Me' : p.name)}<span class="c">${p.count}</span></span>`).join('') : ''}</div>
        <span class="grow"></span>
        ${f && st.section !== 'cands' ? `<label class="mut">Group by <select class="tk-gb" title="The filter's groups: the board's lanes, the list's sections">${groupOptions(f.group_by)}</select></label>` : ''}
        <button class="btn" data-nav="refresh" title="Read the board again">⟳</button>
        <button class="btn" data-nav="back" title="Back to the code (Ctrl+Alt+T)">Back to code</button>
      </div>
      <div class="tk-board">${body}</div>`;
    const gbSel = main.querySelector('.tk-gb');
    if (gbSel) gbSel.onchange = async () => {
      let v = gbSel.value;
      if (v === '?') {
        v = await ide.ui.input('Group by a field of the tracker: data.<name>', 'data.', 'e.g. data.sprint');
        if (!v) { drawMain(); return; }
      }
      try { await call('filter_group', { id: f.id, group_by: v || null }); load(); } catch (e) { fail(e); }
    };
  }

  // ------------------------------------------------------------------ the flyout of quick filters
  function filtersFlyout(anchor) {
    closeFly();
    const r = anchor.getBoundingClientRect(), base = st.root.getBoundingClientRect();
    const fly = document.createElement('div');
    fly.className = 'tk-fly';
    fly.style.left = `${r.right - base.left + 4}px`; fly.style.top = `${r.top - base.top}px`;
    const fs = b().filters;
    fly.innerHTML = `${fs.length ? fs.map((f) => `<div class="it ${st.filter === f.id ? 'on' : ''}" data-f="${esc(f.id)}">
        <span class="grow" title="${esc(f.kind === 'tracker' ? `${f.tracker || 'tracker'}: ${f.query || ''}` : JSON.stringify(f.rules || []))}">${esc(f.title)}</span>
        <span class="kind">${f.view === 'list' ? '☰ list' : ''}${f.kind === 'tracker' ? ` ${esc(f.tracker || 'tracker')}` : ''}</span><span class="x" data-del="${esc(f.id)}" title="Remove the filter">✕</span></div>`).join('')
      : '<div class="tk-empty">No quick filters yet</div>'}
      <div class="sep"></div><div class="it" data-f-new="1">＋ Add a filter…</div>`;
    st.root.appendChild(fly);
    fly.onclick = async (e) => {
      const del = e.target.closest('[data-del]');
      if (del) {
        e.stopPropagation();
        if (await ide.ui.confirm(`Remove the filter "${fs.find((x) => x.id === del.dataset.del)?.title}"?`, 'Remove', 'Keep')) {
          await call('config_delete', { table: 'filters', id: del.dataset.del }).catch(fail);
          if (st.filter === del.dataset.del) setFilter(null); else load();
        }
        closeFly();
        return;
      }
      const it = e.target.closest('[data-f]');
      if (it) { closeFly(); setFilter(it.dataset.f); return; }
      if (e.target.closest('[data-f-new]')) { closeFly(); filterModal(); }
    };
    setTimeout(() => document.addEventListener('mousedown', st.flyOut = (e) => { if (!fly.contains(e.target)) closeFly(); }, true), 0);
    st.fly = fly;
  }
  function closeFly() {
    st.fly?.remove(); st.fly = null;
    if (st.flyOut) { document.removeEventListener('mousedown', st.flyOut, true); st.flyOut = null; }
  }
  ide.onDispose(closeFly);
  function setFilter(id) { st.filter = id; st.section = 'board'; ide.storage.set('filter', id); ide.storage.set('section', 'board'); load(); }
  function setSection(x) { st.section = x; ide.storage.set('section', x); draw(); }
  function setPerson(id) { st.person = st.person === id ? null : id; ide.storage.set('person', st.person); load(); }

  // ------------------------------------------------------------------ modals (inside the screen)
  function modal(html, cls = '') {
    closeModal();
    const bg = document.createElement('div');
    bg.className = 'tk-modal-bg';
    bg.innerHTML = `<div class="tk-modal ${cls}">${html}</div>`;
    bg.addEventListener('mousedown', (e) => { if (e.target === bg) closeModal(); });
    bg.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); closeModal(); } });
    bg.tabIndex = -1;
    bg.style.outline = 'none';
    st.root.appendChild(bg);
    st.modal = bg;
    // Esc needs the focus inside (a refresh redraws the window)
    setTimeout(() => { if (st.modal === bg && !bg.contains(document.activeElement)) bg.focus({ preventScroll: true }); }, 0);
    return bg.firstElementChild;
  }
  function closeModal() { st.modal?.remove(); st.modal = null; st.open = null; st.root?.focus(); }

  function queueModal(key = '') {
    const m = modal(`
      <div class="tk-mh"><span class="t">Queue a ticket</span><button class="x" data-x>✕</button></div>
      <div class="tk-mb tk-form">
        <label>Ticket</label><input type="text" name="key" placeholder="PROJ-123" list="tk-keys" value="${esc(key)}">
        <datalist id="tk-keys">${[...new Set(b().lanes.flatMap((l) => l.tickets.map((t) => t.key)))].map((k) => `<option value="${esc(k)}">`).join('')}</datalist>
        <label>Reason: why it needs your reaction</label><textarea name="reason" placeholder="Look at the answer to my comment"></textarea>
      </div>
      <div class="tk-foot"><button class="btn" data-x>Cancel</button><button class="btn pri" data-ok>Queue</button></div>`, 'small');
    const ok = async () => {
      const k = m.querySelector('[name=key]').value.trim(), reason = m.querySelector('[name=reason]').value.trim();
      if (!k || !reason) { ide.ui.toast('A ticket and a reason are needed'); return; }
      try { await call('queue_add', { key: k, reason }); closeModal(); load(); } catch (e) { fail(e); }
    };
    m.querySelector('[data-ok]').onclick = ok;
    m.querySelectorAll('[data-x]').forEach((x) => { x.onclick = closeModal; });
    m.querySelector('[name=reason]').onkeydown = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) ok(); };
    (key ? m.querySelector('[name=reason]') : m.querySelector('[name=key]')).focus();
  }

  function filterModal() {
    const rules = [{ field: 'status', op: 'eq', value: '' }];
    const m = modal(`
      <div class="tk-mh"><span class="t">New quick filter</span><button class="x" data-x>✕</button></div>
      <div class="tk-mb tk-form">
        <label>Title</label><input type="text" name="title" placeholder="My reviews">
        <div class="tk-row"><label class="tk-toggle"><input type="radio" name="kind" value="local" checked> By the fields here</label>
          <label class="tk-toggle"><input type="radio" name="kind" value="tracker"> A query of the tracker</label></div>
        <label>Show as</label>
        <div class="tk-row"><label class="tk-toggle"><input type="radio" name="view" value="board" checked> The board, narrowed</label>
          <label class="tk-toggle"><input type="radio" name="view" value="list"> A list of the tickets it selects</label></div>
        <label>Group by (the board's lanes, the list's sections)</label>
        <input type="text" name="group_by" list="tk-groups" placeholder="nothing; or status, substatus, assignee, priority, data.sprint…">
        <datalist id="tk-groups">${GROUPS.filter(([k]) => k).map(([k]) => `<option value="${k}">`).join('')}</datalist>
        <div data-local class="tk-form"></div>
        <div data-tracker class="tk-form" hidden>
          <label>Tracker</label><input type="text" name="tracker" placeholder="jira">
          <label>Query (the collector of that tracker runs it: JQL, a saved filter's id…)</label><textarea name="query" placeholder="project = CORE AND type = Bug"></textarea>
        </div>
      </div>
      <div class="tk-foot"><button class="btn" data-x>Cancel</button><button class="btn pri" data-ok>Save</button></div>`, 'small');
    const local = m.querySelector('[data-local]');
    const drawRules = () => {
      local.innerHTML = `<label>All of these hold (field: a column, sources, substatus, autofix or data.&lt;name&gt;)</label>
        ${rules.map((r, i) => `<div class="tk-rule" data-i="${i}">
          <input type="text" list="tk-fields" data-k="field" value="${esc(r.field)}">
          <select data-k="op">${Object.entries(OPS).map(([k, v]) => `<option value="${k}" ${r.op === k ? 'selected' : ''}>${v}</option>`).join('')}</select>
          <input type="text" data-k="value" value="${esc(r.value)}" ${['empty', 'set'].includes(r.op) ? 'disabled' : ''} placeholder="value (in: a, b)">
          <button class="tk-act" data-rm="${i}" title="Remove">✕</button></div>`).join('')}
        <datalist id="tk-fields">${FIELDS.map((x) => `<option value="${x}">`).join('')}</datalist>
        <div><button class="tk-act" data-addrule>＋ Rule</button></div>`;
    };
    drawRules();
    local.oninput = local.onchange = (e) => {
      const row = e.target.closest('.tk-rule');
      if (!row) return;
      rules[+row.dataset.i][e.target.dataset.k] = e.target.value;
      if (e.target.dataset.k === 'op') drawRules();
    };
    local.onclick = (e) => {
      if (e.target.closest('[data-addrule]')) { rules.push({ field: '', op: 'eq', value: '' }); drawRules(); }
      const rm = e.target.closest('[data-rm]');
      if (rm) { rules.splice(+rm.dataset.rm, 1); drawRules(); }
    };
    m.querySelectorAll('[name=kind]').forEach((x) => { x.onchange = () => {
      const tr = m.querySelector('[name=kind]:checked').value === 'tracker';
      m.querySelector('[data-tracker]').hidden = !tr; local.hidden = tr;
    }; });
    m.querySelectorAll('[data-x]').forEach((x) => { x.onclick = closeModal; });
    m.querySelector('[data-ok]').onclick = async () => {
      const title = m.querySelector('[name=title]').value.trim();
      if (!title) { ide.ui.toast('The filter needs a title'); return; }
      const kind = m.querySelector('[name=kind]:checked').value;
      const view = m.querySelector('[name=view]:checked').value;
      const args = kind === 'tracker'
        ? { title, kind, tracker: m.querySelector('[name=tracker]').value.trim(), query: m.querySelector('[name=query]').value.trim() }
        : { title, kind, rules: rules.filter((r) => r.field).map((r) => ({ ...r, value: r.op === 'in' ? String(r.value).split(',').map((x) => x.trim()) : r.value })) };
      const group_by = m.querySelector('[name=group_by]').value.trim() || null;
      try { const f = await call('filter_save', { ...args, view, group_by }); closeModal(); setFilter(f.id); } catch (e) { fail(e); }
    };
    m.querySelector('[name=title]').focus();
  }

  // the ticket's window: Overview (state, links, the agent's part), Description (markdown, the whole height), History
  async function openTicket(key, refresh = false) {
    if (refresh && (!st.modal || st.open !== key)) return;
    let t;
    try { t = await call('ticket', { key }); } catch (e) { fail(e); return; }
    if (refresh && st.open !== key) return;
    const keepMsg = refresh ? st.modal?.querySelector('[name=msg]')?.value : '';
    const typing = refresh && document.activeElement?.name === 'msg' && st.modal?.contains(document.activeElement);
    const keepScroll = refresh ? st.modal?.querySelector('.tk-mb')?.scrollTop || 0 : 0;
    if (!refresh) st.tab = 'overview';
    const sub = t.substatuses.find((x) => x.id === t.substatus);
    const tab = (id, title, n) => `<div class="tk-tab ${st.tab === id ? 'on' : ''}" data-tab="${id}">${title}${n ? `<span class="n">${n}</span>` : ''}</div>`;
    const target = t.sessions.length ? `the session “${esc(t.sessions[0].name)}”` : 'the project’s agent session';
    const m = modal(`
      <div class="tk-mh"><span class="k">${esc(t.key)}</span><span class="t">${esc(t.title || '')}</span><button class="x" data-x title="Close (Esc)">✕</button></div>
      <div class="tk-tabs">${tab('overview', 'Overview')}${tab('description', 'Description')}${tab('history', 'History', t.history.length)}</div>
      <div class="tk-mb fill">
        <div class="tk-pane ${st.tab === 'overview' ? 'on' : ''}" data-pane="overview">
          ${t.queue.map((q) => `<div class="tk-qitem"><span>⚑</span><span class="r"><b>Needs attention${q.kind === 'substatus' ? ' (sub-status)' : ''}:</b> ${esc(q.reason)}</span>
            ${(q.actions || []).map((a, i) => actBtn(a, `data-qid="${q.id}" data-qa="${i}"`)).join('')}
            <button class="btn" data-seen="${q.id}" title="Off the attention queue">Seen</button></div>`).join('')}
          ${t.actions.length ? `<div class="tk-acts">${t.actions.map((a) => actBtn(a, `data-act="${esc(a.id)}"`)).join('')}</div>` : ''}
          <div class="tk-kv">
            <span class="l">Tracker</span><span>${t.url ? `<a data-url="${esc(t.url)}">${esc(t.tracker || 'Open')} ↗</a>` : '<span class="mut">no link</span>'}</span>
            <span class="l">Status</span><span>${esc(t.status || '—')}</span>
            <span class="l">Sub-status</span><span class="tk-row">
              <select name="sub"><option value="">—</option>${t.substatuses.map((x) => `<option value="${esc(x.id)}" ${x.id === t.substatus ? 'selected' : ''}>${esc(x.title)}${x.quiet ? ' · quiet' : ''}</option>`).join('')}</select>
              ${sub ? `<span class="tk-chip" style="--c:${esc(sub.color || AGENT)}">${esc(sub.title)}</span>` : ''}
              ${t.state.note ? `<span class="mut">${esc(t.state.note)}</span>` : ''}
              ${!t.substatuses.length ? '<span class="mut">none configured</span>' : ''}</span>
            <span class="l">Assignee</span><span>${esc(t.assignee_name || t.assignee || '—')}</span>
            <span class="l">Reviewers</span><span class="tk-revs">${(t.reviewers || []).length ? t.reviewers.map((r) => `<span class="tk-rev ${r.me ? 'me' : ''}" title="${esc(r.sources.join(', '))}">${esc(r.me ? `${r.name} (you)` : r.name)}${r.state ? ` <span class="st ${esc(r.state)}">${esc(REVIEW[r.state] || r.state)}</span>` : ''}</span>`).join('')
              : '<span class="mut">none</span>'}</span>
            <span class="l">Pull requests</span><span>${t.prs.length ? t.prs.map((p) => `<div><a data-url="${esc(p.url || '')}">${esc(p.id)}</a>
                <span class="mut">${esc([p.state, p.review_state].filter(Boolean).join(' · '))}</span></div>`).join('') : '<span class="mut">none</span>'}</span>
            <span class="l">CI</span><span>${t.prs.some((p) => p.ci_state) ? t.prs.filter((p) => p.ci_state).map((p) => `<div>${ciChip({ state: p.ci_state, kind: p.ci_kind }, `CI of ${p.id}`)}${t.prs.length > 1 ? ` <span class="mut">${esc(p.id)}</span>` : ''}</div>`).join('') : '<span class="mut">no CI yet</span>'}</span>
            <span class="l">Sources</span><span>${t.reasons.length ? t.reasons.map((r) => `<div>${esc(r.source)}${r.reason && r.reason !== r.source ? ` <span class="mut">— ${esc(r.reason)}</span>` : ''}</div>`).join('') : '<span class="mut">not on the board</span>'}</span>
            ${t.fields.map((f) => `<span class="l">${esc(f.title)}</span><span><span class="tk-chip" style="--c:${esc(f.color || 'var(--mut)')}">${esc(f.value)}</span></span>`).join('')}
          </div>
          <div class="tk-agent">
            <div class="hd">✦ Agent</div>
            <div class="tk-kv">
              <span class="l">Sessions</span><span>${t.sessions.length ? t.sessions.map((x) => `<div class="tk-sess"><span class="tk-dot ${x.active ? 'on' : ''}"></span>
                  <a data-chat="${esc(x.id)}" data-title="${esc(x.name)}" title="Open its chat in nspace">${esc(x.name)}</a>
                  <span class="mut">${ago(x.last_seen)}</span><span class="grow"></span>
                  <a class="tk-open" data-chat="${esc(x.id)}" data-title="${esc(x.name)}" title="Its chat in nspace">nspace</a>
                  ${x.url ? `<a class="tk-open" data-ext="${esc(x.id)}" title="${esc(x.url)}">Claude Code ↗</a>` : ''}</div>`).join('') : '<span class="mut">none: messages go to the project’s session</span>'}</span>
            </div>
            <span class="tk-switch ${t.autofix ? 'on' : ''}" data-autofix role="switch" aria-checked="${t.autofix}" tabindex="0">
              <span class="tr"></span><span>Auto-fix</span><span class="sub">${t.autofix
                ? 'on: what the collectors find (a failed CI, a review, a conflict…) goes to the session to fix'
                : 'off: the collectors send nothing to the agent'}</span></span>
            ${t.autofix ? `<div class="tk-af">
              <label>Sends to <select name="afsess"><option value="">the latest linked session${t.sessions[0] ? ` (${esc(t.sessions[0].name)})` : ': none - the events go to Needs attention'}</option>
                ${t.sessions.map((x) => `<option value="${esc(x.id)}" ${x.id === t.autofix_session ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}</select></label>
              ${(t.autofix_log || []).length ? `<div class="tk-aflog">${t.autofix_log.map((x) => `<div><span class="mut">${ago(x.at)}</span>
                <b>${esc(x.kind)}</b> ${esc(x.title || '')} <span class="mut">${x.source ? `from ${esc(x.source)} · ` : ''}${esc({ delivered: 'sent to the session', no_session: 'no session: in Needs attention' }[x.status] || x.status)}</span></div>`).join('')}</div>`
                : '<div class="mut">No events yet: the collectors send them as they find something.</div>'}
            </div>` : ''}
            <div class="tk-form">
              <label>Message to ${target} (Ctrl+Enter)</label>
              <textarea name="msg" placeholder="What should the agent do with ${esc(t.key)}?">${esc(keepMsg || '')}</textarea>
              <div class="tk-row"><span class="grow"></span><button class="tk-agent-btn" data-send>Send to agent</button></div>
            </div>
          </div>
        </div>
        <div class="tk-pane md-pane ${st.tab === 'description' ? 'on' : ''}" data-pane="description">
          <div class="tk-md" data-desc>${t.description ? md(t.description) : '<span class="mut">Loading…</span>'}</div>
        </div>
        <div class="tk-pane ${st.tab === 'history' ? 'on' : ''}" data-pane="history">
          <div class="tk-md">${t.history.length ? t.history.map((h) => `<div class="tk-hrow">
            <span class="mut">${esc(new Date(h.at * 1000).toLocaleString())}</span> <b>${esc(EVENTS[h.event] || h.event)}</b>
            ${h.event === 'set' ? `${esc(subTitle(t, h.from_sub))} → ${esc(subTitle(t, h.to_sub))}` : ''}
            ${h.note ? `<span>— ${esc(h.note)}</span>` : ''} ${h.source ? `<span class="mut">(${esc(h.source)})</span>` : ''}</div>`).join('') : '<span class="mut">No sub-status changes yet</span>'}</div>
        </div>
      </div>`, 'big');
    st.open = key;
    m.querySelector('.tk-mb').scrollTop = keepScroll;
    if (typing) { const box = m.querySelector('[name=msg]'); box.focus({ preventScroll: true }); box.selectionStart = box.selectionEnd = box.value.length; }
    m.querySelector('[data-x]').onclick = closeModal;
    m.querySelector('.tk-tabs').onclick = (e) => {
      const x = e.target.closest('[data-tab]');
      if (!x) return;
      st.tab = x.dataset.tab;
      m.querySelectorAll('[data-tab]').forEach((y) => y.classList.toggle('on', y === x));
      m.querySelectorAll('[data-pane]').forEach((y) => y.classList.toggle('on', y.dataset.pane === st.tab));
    };
    m.querySelector('[name=sub]').onchange = async (e) => {
      const id = e.target.value;
      const s = t.substatuses.find((x) => x.id === id);
      const note = id && !s?.quiet ? await ide.ui.input(`Why "${s?.title || id}"? (it goes to Needs attention)`, '', 'the reason in the queue') : null;
      try { await call('set_state', { key, substatus: id || null, note }); reload(); } catch (err) { fail(err); }
    };
    const sw = m.querySelector('[data-autofix]');
    const flip = () => { const on = !sw.classList.contains('on'); sw.classList.toggle('on', on); call('set_state', { key, autofix: on }).then(reload, fail); };
    sw.onclick = flip;
    const afs = m.querySelector('[name=afsess]');
    if (afs) afs.onchange = () => call('set_state', { key, autofix_session: afs.value || null }).then(reload, fail);
    sw.onkeydown = (e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); flip(); } };
    const sendMsg = async () => {
      const box = m.querySelector('[name=msg]'), text = box.value.trim();
      if (!text) return;
      try {
        const r = await call('send', { key, text });
        if (!r.sent) await ide.agent.send(`${key}: ${text}`, { ticket: key });
        box.value = '';
        ide.ui.toast(r.sent ? 'Sent to the ticket\'s session' : 'Sent to the project\'s session');
      } catch (err) { fail(err); }
    };
    m.querySelector('[data-send]').onclick = sendMsg;
    m.querySelector('[name=msg]').onkeydown = (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendMsg(); } };
    m.onclick = async (e) => {
      const seen = e.target.closest('[data-seen]');
      if (seen) { await call('queue_seen', { id: +seen.dataset.seen }).catch(fail); load(); openTicket(key, true); return; }
      const qa = e.target.closest('[data-qid]');
      if (qa) { const q = t.queue.find((x) => String(x.id) === qa.dataset.qid); runInline(q?.actions?.[+qa.dataset.qa], key); return; }
      const act = e.target.closest('[data-act]');
      if (act) { runAction(act.dataset.act, key); return; }
      const chat = e.target.closest('[data-chat]');
      if (chat) { closeModal(); ide.screens.hide(); ide.commands.run('agents.open', { session: chat.dataset.chat, title: chat.dataset.title }); return; }
      const ext = e.target.closest('[data-ext]');
      if (ext) { call('open_session', { id: ext.dataset.ext }).then((r) => { if (!r.opened) ide.ui.toast(`Could not open ${r.url || 'the session'}`); }, fail); return; }
      const link = e.target.closest('[data-url]');
      if (link?.dataset.url) openUrl(link.dataset.url);
    };
    if (!t.description) {
      call('describe', { key }).then((d) => {
        const box = m.querySelector('[data-desc]');
        if (box && st.open === key) box.innerHTML = d.markdown ? md(d.markdown) : '<span class="mut">No description: the tracker\'s collector puts it into tickets.data.description_md (asked now)</span>';
      }, () => {});
    }
  }

  // a ticket candidate: where it came from, what happened (markdown); our buttons: Ask the agent to investigate (violet),
  // then the buttons of the plugin that found it, Remove… (asked first) and Close - where Close is in every window
  async function openCandidate(id, refresh = false) {
    if (refresh && st.open !== `cand:${id}`) return;
    let c;
    try { c = await call('candidate', { id }); } catch (e) { fail(e); return; }
    const m = modal(`
      <div class="tk-mh"><span class="k">Candidate</span><span class="t">${esc(c.title)}</span><button class="x" data-x title="Close (Esc)">✕</button></div>
      <div class="tk-mb fill">
        <div class="tk-cand-meta">${[c.source && `from ${esc(c.source)}`, c.project && `project ${esc(c.project)}`,
          `seen ${ago(c.updated_at)} ago`, c.url && `<a class="tk-link" data-url="${esc(c.url)}">where it happened ↗</a>`,
          c.status !== 'open' && `<b>${esc(c.status)}${c.ticket_key ? ` → ${esc(c.ticket_key)}` : ''}</b>`].filter(Boolean).join('<span>·</span>')}</div>
        <div class="tk-md" style="padding:0">${c.body ? md(c.body) : '<span class="mut">No details</span>'}</div>
      </div>
      <div class="tk-foot">
        <button class="tk-agent-btn" data-investigate title="The agent gets what happened and looks into it">Ask the agent to investigate</button>
        ${c.actions.map((a, i) => actBtn(a, `data-ca="${i}"`)).join('')}
        ${c.status === 'open' ? '<button class="btn danger" data-remove title="Off the list for good: its plugin does not bring it back">Remove…</button>'
          : '<button class="btn" data-reopen>Back to the list</button>'}
        <span class="grow" style="flex:1"></span>
        <button class="btn" data-x>Close</button>
      </div>`, 'big');
    st.open = `cand:${id}`;
    m.querySelectorAll('[data-x]').forEach((b) => { b.onclick = closeModal; });
    const setStatus = (status, ticket_key) => call('candidate_set', { id, status, ticket_key }).then(() => { closeModal(); load(); }, fail);
    m.onclick = async (e) => {
      if (e.target.closest('[data-remove]')) { if (await confirmRemove(c.title)) setStatus('dismissed'); return; }
      if (e.target.closest('[data-reopen]')) { setStatus('open'); return; }
      if (e.target.closest('[data-investigate]')) {
        const text = `Investigate a ticket candidate (#${c.id}${c.source ? `, from ${c.source}` : ''}): ${c.title}${c.url ? `\n${c.url}` : ''}${c.body ? `\n\n${c.body}` : ''}`;
        try { await ide.agent.send(text, { candidate: c.id }); ide.ui.toast('Sent to the agent'); } catch (err) { fail(err); }
        return;
      }
      const ca = e.target.closest('[data-ca]');
      if (ca) { runCandidate(c, +ca.dataset.ca); return; }
      const link = e.target.closest('[data-url]');
      if (link?.dataset.url) openUrl(link.dataset.url);
    };
  }
  // removing a candidate is asked first: it leaves the list for good (the same finding again does not bring it back)
  const confirmRemove = (title) => ide.ui.confirm(
    `Remove the ticket candidate "${title}"?\n\nIt leaves the list; its plugin does not bring it back when it finds the same again.`,
    'Remove', 'Keep');
  async function runCandidate(c, i) {
    try {
      const r = await call('candidate_action', { id: c.id, index: i });
      if (r.kind === 'agent') { await ide.agent.send(r.text, { candidate: c.id }); ide.ui.toast('Sent to the agent'); }
      else if (r.kind === 'url') openUrl(r.url);
      else if (r.kind === 'command') await ide.commands.run(r.command, r.args || {});
      else ide.ui.toast('Done');
      reload();
    } catch (e) { fail(e); }
  }

  function openUrl(url) {
    if (/^https?:\/\//.test(url)) ide.ui.open(url).catch(() => window.open(url, '_blank'));
    else ide.ui.toast(`Not a web link: ${url}`);
  }

  // a configured button of a ticket (ticket_actions): the backend runs agent / tool / rpc, the window command / url
  async function runAction(id, key) {
    try {
      const r = await call('run_action', { id, key });
      if (r.kind === 'agent') {
        if (!r.sent) await ide.agent.send(r.text, { ticket: key });
        ide.ui.toast(r.sent ? 'Sent to the ticket\'s session' : 'Sent to the project\'s session');
      } else if (r.kind === 'url') openUrl(r.url);
      else if (r.kind === 'command') await ide.commands.run(r.command, r.args || {});
      else ide.ui.toast('Done');
      reload();
    } catch (e) { fail(e); }
  }
  // a button that came with a queue item: {title, command?, args?, url?, tool?, text? (to the agent)}
  async function runInline(a, key) {
    if (!a) return;
    try {
      if (a.url) openUrl(a.url);
      else if (a.command) await ide.commands.run(a.command, a.args || {});
      else if (a.tool) { await ide.backend.tool(a.tool, a.args || {}); ide.ui.toast('Done'); }
      else if (a.text || a.kind === 'agent') {
        const r = await call('send', { key, text: a.text || a.title });
        if (!r.sent) await ide.agent.send(`${key}: ${a.text || a.title}`, { ticket: key });
        ide.ui.toast('Sent to the agent');
      }
      reload();
    } catch (e) { fail(e); }
  }

  // ------------------------------------------------------------------ the screen
  ide.screens.register('tickets', {
    title: 'Tickets', icon: '▦', keys: 'Ctrl+Alt+T',        // its button in the status line
    fontSize: ide.storage.get('font_size', 14),             // [plugins.tickets] font_size: read below
    create(el) {
      el.innerHTML = '<div class="tk" tabindex="-1" style="position:relative;outline:none"><aside class="tk-side"></aside><section class="tk-main"></section></div>';
      st.root = el.firstElementChild;
      st.root.nsContext = () => ({ panel: 'Tickets', filter: st.filter, person: st.person, ticket: st.open,
                                   queue: (st.board?.queue || []).map((q) => `${q.ticket_key}: ${q.reason}`) });
      st.root.addEventListener('click', (e) => {
        const nav = e.target.closest('[data-nav]');
        if (nav) {
          const n = nav.dataset.nav;
          if (n === 'all') { setFilter(null); if (st.person) setPerson(st.person); }
          else if (n === 'cands') setSection('cands');
          else if (n === 'filters') filtersFlyout(nav);
          else if (n === 'clear') { e.stopPropagation(); setFilter(null); }
          else if (n === 'queue-add') queueModal();
          else if (n === 'refresh') load();
          else if (n === 'back') ide.screens.hide();
          return;
        }
        const fold = e.target.closest('[data-fold]');
        if (fold) {
          const id = `side:${fold.dataset.fold}`;
          st.folded.has(id) ? st.folded.delete(id) : st.folded.add(id);
          ide.storage.set('folded', [...st.folded]);
          drawSide();
          return;
        }
        const cmore = e.target.closest('[data-cmore]');
        if (cmore) {
          e.stopPropagation();
          const id = +cmore.dataset.cmore;
          ide.ui.menu([
            { title: 'Open', run: () => openCandidate(id) },
            { title: 'Remove…', run: async () => {
              const title = (st.board?.candidates || []).find((x) => x.id === id)?.title || `#${id}`;
              if (await confirmRemove(title)) call('candidate_set', { id, status: 'dismissed' }).then(load, fail);
            } },
          ], cmore);
          return;
        }
        const cand = e.target.closest('[data-cand]');
        if (cand && !st.root.querySelector('.tk-modal-bg')?.contains(cand)) { openCandidate(+cand.dataset.cand); return; }
        const more = e.target.closest('[data-more]');
        if (more) {
          e.stopPropagation();
          const id = +more.dataset.more, key = more.closest('[data-key]').dataset.key;
          ide.ui.menu([
            { title: 'To the top of the queue', run: () => call('queue_move', { key, to: 'top' }).then(load, fail) },
            { title: 'To the end of the queue', run: () => call('queue_move', { key, to: 'bottom' }).then(load, fail) },
            '-',
            { title: (b().queue.find((x) => x.ticket_key === key)?.count || 1) > 1 ? 'Seen: every reason of it' : 'Seen',
              run: () => call('queue_seen', { key }).then(load, fail) },
            { title: `Open ${key}`, run: () => openTicket(key) },
          ], more);
          return;
        }
        const qa = e.target.closest('[data-qa]');
        if (qa && !qa.dataset.qid) {
          e.stopPropagation();
          const qel = qa.closest('[data-q]');
          const q = b().queue.find((x) => String(x.id) === qel.dataset.q);
          runInline(q?.actions?.[+qa.dataset.qa], q?.ticket_key);
          return;
        }
        const act = e.target.closest('.tk-card [data-act], .tk-li [data-act]');
        if (act) { e.stopPropagation(); runAction(act.dataset.act, act.closest('[data-key]').dataset.key); return; }
        const person = e.target.closest('[data-person]');
        if (person) { setPerson(person.dataset.person); return; }
        const lane = e.target.closest('[data-lane]');
        if (lane) {
          const id = lane.dataset.lane;
          st.folded.has(id) ? st.folded.delete(id) : st.folded.add(id);
          ide.storage.set('folded', [...st.folded]);
          drawMain();
          return;
        }
        const card = e.target.closest('.tk-card, .tk-li, .tk-q[data-key]');
        if (card && !st.root.querySelector('.tk-modal-bg')?.contains(card)) openTicket(card.dataset.key);
      });
      st.root.addEventListener('keydown', kbdKey);
      st.root.addEventListener('mousedown', () => { if (st.kbd) { st.kbd = null; markKbd(); } });
      load();
      return {
        shown() { load(); clearInterval(st.timer); st.timer = setInterval(() => { if (!st.modal) load(); }, 60000); },
        hidden() { clearInterval(st.timer); closeFly(); },
        focus() { st.root.focus(); },
        dispose() { clearInterval(st.timer); st.root = null; },
      };
    },
  });
  ide.onDispose(() => clearInterval(st.timer));
  ide.backend.on('changed', reload);
  call('config').then((c) => {
    if (!c.font_size) return;
    ide.storage.set('font_size', c.font_size);
    ide.screens.update('tickets', { fontSize: c.font_size });
  }, () => {});

  ide.commands.register({ id: 'tickets.toggle', title: 'Tickets: Board', keys: ['Ctrl+Alt+T'], menu: 'View',
                          description: 'the Tickets screen in place of the IDE, or back', run: () => ide.screens.toggle('tickets') });
  ide.commands.register({ id: 'tickets.open', title: 'Tickets: Open a Ticket', description: 'args {key}: its window on the Tickets screen',
    run: async (args = {}) => {
      const key = args.key || await ide.ui.input('Ticket', '', 'PROJ-123');
      if (!key) return;
      ide.screens.show('tickets');
      await load();
      openTicket(key.trim());
    } });
  ide.commands.register({ id: 'tickets.queue', title: 'Tickets: Queue a Ticket', description: 'args {key?}: asks for the reason',
    run: (args = {}) => { ide.screens.show('tickets'); queueModal(args.key || ''); } });
}
