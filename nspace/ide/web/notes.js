// Code notes (the window; the terminal: tui_notes.py). A note goes on the caret's line or on the selection, in the
// editor or in a diff: a right click on the code, or Ctrl+Q, W. The user's notes and answers do not go to the agent
// at once: they gather (pending) in the Code Notes panel on the left (Ctrl+E, 5) and go all together with "Send".
// The panel's tabs: Pending (not sent yet), Notes (the worktree's threads), Review pending (answers to review notes
// not sent yet), Review (review notes a plugin collected: a pull request's comments). A note shows as a mark left of
// its line; a click opens its window: the whole thread, the messages not sent marked, an answer added. The agent adds
// notes and messages of its own (code_note_add, thread_message). The threads live in the service (threads.py).
export function initNotes(d) {
  const { call, S, dock, esc, base, toast, fail, confirmDialog, openFile, contextMenu, samePath, runAction, status } = d;
  const N = { data: { code: [], review: [], root: '' }, tab: null, picked: false, sel: 0, el: null, win: null, gen: 0 };
  const TABS = [
    { id: 'pending', title: 'Pending', rows: () => N.data.code.filter((t) => t.pending), kind: 'code' },
    { id: 'notes', title: 'Notes', rows: () => N.data.code.filter((t) => t.sent), kind: 'code' },
    { id: 'rpending', title: 'Review pending', rows: () => N.data.review.filter((t) => t.pending), kind: 'review' },
    { id: 'review', title: 'Review', rows: () => N.data.review, kind: 'review' },
  ];
  const tabOf = (id) => TABS.find((x) => x.id === id) || TABS[1];
  const all = () => [...N.data.code, ...N.data.review];
  const find = (id) => all().find((t) => t.id === id);
  const lineOf = (t) => ((t.anchor?.start?.line ?? -1) + 1);
  const endOf = (t) => ((t.anchor?.end?.line ?? t.anchor?.start?.line ?? -1) + 1);
  const where = (t) => { const a = t.anchor || {}; if (!a.file) return '(no place in the code)'; const l = lineOf(t), e = endOf(t); return `${a.file}${l ? `:${l}${e > l ? `-${e}` : ''}` : ''}`; };
  const who = (m) => (m.role === 'user' ? 'You' : m.role === 'agent' ? 'Agent' : (m.author || m.role));
  const when = (t) => { if (!t) return ''; const x = new Date(t * 1000); return x.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }); };
  const first = (t) => (t.messages || []).find((m) => (m.text || '').trim()) || {};
  // the tab first shown: Pending when something waits, else the notes
  const defaultTab = () => (TABS[0].rows().length ? 'pending' : TABS[2].rows().length ? 'rpending' : TABS[1].rows().length || !TABS[3].rows().length ? 'notes' : 'review');

  async function load() {
    const gen = ++N.gen;
    if (!S.project || S.svc?.state !== 'connected') { N.data = { code: [], review: [], root: '' }; draw(); applyAll(); return; }
    let data;
    try { data = await call('notes', { pid: S.project }); } catch (e) { console.error('notes', e); return; }
    if (gen !== N.gen) return;
    N.data = data;
    if (!N.picked || !TABS.find((x) => x.id === N.tab)) N.tab = defaultTab();
    draw();
    applyAll();
    if (N.win) N.win.redraw();
  }
  let timer = null;
  const reload = () => { clearTimeout(timer); timer = setTimeout(() => load().catch(fail), 150); };

  // ------------------------------------------------------------------ the marks left of the lines
  function marksOf(list) {
    const by = new Map();
    for (const t of list) {
      const l = lineOf(t);
      if (l < 1) continue;
      const m = by.get(l) || { line: l, count: 0, status: 'resolved', draft: false, title: [] };
      m.count++;
      if (t.status !== 'resolved') m.status = 'open';
      if (t.pending) m.draft = true;
      m.title.push(`${t.kind === 'review' ? 'Review: ' : ''}${(first(t).text || '').slice(0, 80)}`);
      by.set(l, m);
    }
    return [...by.values()].map((m) => ({ ...m, title: m.title.join('\n') }));
  }
  const ofPath = (path, side) => all().filter((t) => t.anchor?.path && path && samePath(t.anchor.path, path)
    && (side === undefined || (side === 'a') === (t.anchor.side === 'a')));
  function apply(t) {
    if (!t) return;
    try {
      if (t.editor) t.editor.setMarks(marksOf(ofPath(t.path)));
      else if (t.diff?.setMarks) {
        const path = diffPath(t);
        t.diff.setMarks('b', marksOf(ofPath(path, 'b')));
        t.diff.setMarks('a', marksOf(ofPath(path, 'a')));
      }
    } catch (e) { console.error('note marks', e); }
  }
  function applyAll() { for (const t of S.tabs.values()) apply(t); }
  function diffPath(t) {
    if (t.source?.path) return t.source.path;
    const p = S.snap?.projects?.find((x) => x.id === (t.diffPid || S.project));
    return p && t.source?.rel ? `${p.root}/${t.source.rel}`.replace(/[\\/]+/g, '/') : null;
  }
  function onMarkClick(path, line, e, side) {
    const here = ofPath(path, side).filter((t) => lineOf(t) === line);
    if (here.length === 1) return openWin(here[0]);
    contextMenu(here.map((t) => ({ title: `${t.kind === 'review' ? 'Review · ' : ''}${(first(t).text || where(t)).slice(0, 70)}`, run: () => openWin(t) })),
      { x: e?.clientX || 200, y: e?.clientY || 200 });
  }

  // ------------------------------------------------------------------ a new note: the caret's line or the selection
  function placeHere(t = S.tabs.get(S.active)) {
    if (!t) return null;
    let c, path, side = null, rev = null;
    if (t.editor) { c = t.editor.cursor(); path = t.path; }
    else if (t.diff) {
      c = t.diff.cursor(); path = diffPath(t); side = c.side || 'b';
      rev = side === 'a' ? (t.diffBase || (t.diffCommit ? `${t.diffCommit}^` : 'HEAD')) : (t.diffCommit || null);
    } else return null;
    if (!path) return null;
    const s = c.selection;
    let line = c.line, end = c.line;
    if (s) { line = s.line; end = s.end_col === 1 && s.end_line > s.line ? s.end_line - 1 : s.end_line; }
    return { path, line, end_line: end, selection: s?.text || null, side, rev, tab: t };
  }
  function addNote() {
    const p = placeHere();
    if (!p) return toast('A code note goes on a line of a file or of a diff: put the caret there (or select the lines)');
    if (S.svc?.state !== 'connected') return toast('Code notes need the nspace service');
    openWin(null, p);
  }
  // the right click on the code: the caret goes there (unless it is inside the selection), then the menu
  function textMenu(t, e) {
    const view = t.editor ? t.editor.view : t.diff ? (t.diff.sideOf(e.target) === 'a' ? t.diff.view.a : t.diff.view.b) : null;
    if (!view) return;
    if (t.diff) t.diff.setSide(t.diff.sideOf(e.target) || 'b');
    const pos = view.posAtCoords({ x: e.clientX, y: e.clientY });
    const sel = view.state.selection.main;
    if (pos != null && (sel.empty || pos < sel.from || pos > sel.to)) view.dispatch({ selection: { anchor: pos } });
    view.focus();
    e.preventDefault();
    const items = [{ title: sel.empty || pos < sel.from || pos > sel.to ? 'Add Code Note…' : 'Add Code Note on the Selection…', keys: 'Ctrl+Q, W', run: () => addNote() }];
    const here = (t.editor ? ofPath(t.path) : ofPath(diffPath(t), t.diff.side())).filter((x) => lineOf(x) === view.state.doc.lineAt(pos ?? sel.head).number);
    for (const x of here) items.push({ title: `Open Note: ${(first(x).text || '').slice(0, 50)}`, run: () => openWin(x) });
    items.push('-', { title: 'Go to Declaration', keys: 'Ctrl+B', run: () => runAction('definition') },
      { title: 'Find Usages', keys: 'Alt+F7', run: () => runAction('usages') });
    if (t.editor) items.push({ title: 'Annotate with Git Blame', keys: 'Ctrl+Q, L', run: () => runAction('blame') });
    items.push({ title: 'Code Notes Panel', keys: 'Ctrl+E, 5', run: () => show() });
    contextMenu(items, { x: e.clientX, y: e.clientY });
  }

  // ------------------------------------------------------------------ the note's window: the whole thread
  function openWin(t, place = null) {
    closeWin();
    const el = document.createElement('div');
    el.className = 'note-win';
    el.tabIndex = -1;
    document.body.appendChild(el);
    const w = { el, id: t?.id || null, place, editing: null };
    N.win = w;
    const cur = () => (w.id ? find(w.id) : null);
    w.redraw = () => {
      const th = cur();
      if (w.id && !th) { closeWin(); return; }
      const ta = el.querySelector('textarea.nw-new');
      const keep = ta ? ta.value : '';
      const head = th ? `<span class="nw-kind">${th.kind === 'review' ? `Review${th.source ? ` · ${esc(th.source)}` : ''}` : 'Code note'}</span>
          <a href="#" data-a="go" title="${esc(th.anchor?.path || '')}">${esc(where(th))}</a>
          <span class="mut">${th.status === 'resolved' ? '✓ resolved' : 'open'}${th.pending ? ` · ${th.pending} not sent` : ''}</span>
          ${th.url ? `<a href="#" data-a="url" title="${esc(th.url)}">↗</a>` : ''}`
        : `<span class="nw-kind">New code note</span><span>${esc(place.path ? `${base(place.path)}:${place.line}${place.end_line > place.line ? `-${place.end_line}` : ''}` : '')}</span>
          ${place.side === 'a' ? '<span class="mut">(the old side of the diff)</span>' : ''}`;
      const snippet = th ? th.anchor?.snippet || th.anchor?.selection : place.selection;
      const msgs = th ? (th.messages || []).map((m) => `<div class="nw-msg ${m.role} ${m.draft ? 'draft' : ''}" data-m="${m.id}">
          <div class="nw-who"><b>${esc(who(m))}</b> <span class="mut">${esc(when(m.created_at))}</span>
            ${m.draft ? `<span class="nw-unsent" title="waits for Send in the Code Notes panel">not sent</span>
              <a href="#" data-a="edit" data-m="${m.id}">edit</a> <a href="#" data-a="drop" data-m="${m.id}">delete</a>` : ''}
            ${m.meta?.url ? `<a href="#" data-a="murl" data-m="${m.id}">↗</a>` : ''}</div>
          ${w.editing === m.id ? `<textarea class="nw-edit">${esc(m.text)}</textarea><div class="btns"><button class="btn" data-a="cancel">Cancel</button><button class="btn pri" data-a="save" data-m="${m.id}">Save</button></div>`
            : `<div class="nw-text">${esc(m.text)}</div>`}</div>`).join('') : '';
      el.innerHTML = `<div class="nw-head">${head}<span class="grow"></span><button class="tb" data-a="close" title="Close (Esc)">✕</button></div>
        ${snippet ? `<pre class="nw-code">${esc(String(snippet).replace(/\s+$/, ''))}</pre>` : ''}
        <div class="nw-msgs">${msgs || ''}</div>
        <div class="nw-foot"><textarea class="nw-new" placeholder="${th ? 'An answer… it waits with the other notes until you send them' : 'Your note… it waits with the other notes until you send them'}"></textarea>
          <div class="btns">${!th ? '' : th.sent ? `<button class="btn" data-a="resolve">${th.status === 'resolved' ? 'Reopen' : 'Resolve'}</button>`
            : '<button class="btn" data-a="del">Delete note…</button>'}<span class="grow mut">Ctrl+Enter: add · Esc: close</span>
          <button class="btn pri" data-a="add">${th ? 'Add answer' : 'Add note'}</button></div></div>`;
      const nt = el.querySelector('textarea.nw-new');
      nt.value = keep;
      const ms = el.querySelector('.nw-msgs');
      ms.scrollTop = ms.scrollHeight;
      (el.querySelector('textarea.nw-edit') || nt).focus();
    };
    el.nsContext = () => {
      const th = cur();
      return th ? { window: 'Code note', note: th.id, kind: th.kind, at: where(th), status: th.status, messages: (th.messages || []).length, not_sent: th.pending || 0 }
        : { window: 'New code note', at: place?.path ? `${place.path}:${place.line}` : null };
    };
    el.addEventListener('click', (e) => {
      const a = e.target.closest('[data-a]');
      if (!a) return;
      e.preventDefault();
      const th = cur(), mid = +a.dataset.m;
      const run = async () => {
        if (a.dataset.a === 'close') closeWin();
        else if (a.dataset.a === 'go') goTo(th);
        else if (a.dataset.a === 'url') call('open_url', { url: th.url });
        else if (a.dataset.a === 'murl') call('open_url', { url: th.messages.find((m) => m.id === mid)?.meta?.url });
        else if (a.dataset.a === 'add') await addText();
        else if (a.dataset.a === 'edit') { w.editing = mid; w.redraw(); }
        else if (a.dataset.a === 'cancel') { w.editing = null; w.redraw(); }
        else if (a.dataset.a === 'save') {
          const text = el.querySelector('textarea.nw-edit').value.trim();
          if (!text) return toast('Empty: to remove the message use delete');
          await call('note_edit', { thread_id: th.id, mid, text });
          w.editing = null; await load();
        } else if (a.dataset.a === 'drop') {
          if (!await confirmDialog('Delete this message? It was not sent.', 'Delete')) return;
          await call('note_drop', { thread_id: th.id, mid });
          await load();
        } else if (a.dataset.a === 'resolve') await resolve(th);
        else if (a.dataset.a === 'del') {
          if (!await confirmDialog(`Delete the note at ${where(th)}? It was not sent.`, 'Delete')) return;
          await call('note_delete', { thread_id: th.id });
          closeWin(); await load();
        }
      };
      run().catch(fail);
    });
    el.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); if (w.editing) { w.editing = null; w.redraw(); } else closeWin(); }
      else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault(); e.stopPropagation();
        if (e.target.classList.contains('nw-edit')) el.querySelector('[data-a=save]')?.click(); else addText().catch(fail);
      }
      e.stopPropagation();              // the IDE's keys stay out of the text
    });
    async function addText() {
      const ta = el.querySelector('textarea.nw-new');
      const text = ta.value.trim();
      if (!text) return;
      if (w.id) await call('note_message', { thread_id: w.id, text });
      else {
        const p = w.place;
        const r = await call('note_new', { pid: S.project, path: p.path, line: p.line, end_line: p.end_line, text, selection: p.selection, rev: p.rev, side: p.side });
        w.id = r.id; w.place = null;
      }
      ta.value = '';
      await load();
      status('Note added: it waits in Code Notes → Pending until you send them (Ctrl+E, 5)');
    }
    w.redraw();
  }
  function closeWin() {
    if (!N.win) return;
    N.win.el.remove(); N.win = null;
    S.tabs.get(S.active)?.editor?.focus();
  }
  async function goTo(t) {
    if (!t?.anchor?.path) return toast('This note has no place in the code');
    await openFile(t.anchor.path, { line: lineOf(t) || 1, end_line: endOf(t) || undefined });
  }

  // ------------------------------------------------------------------ the panel (left, Ctrl+E, 5)
  function draw() {
    const el = N.el;
    if (!el) return;
    const tab = tabOf(N.tab);
    const rows = tab.rows();
    N.sel = Math.max(0, Math.min(N.sel, rows.length - 1));
    const pend = tab.id === 'pending' || tab.id === 'rpending';
    const svc = S.svc?.state === 'connected';
    el.innerHTML = `<div class="cn-tabs">${TABS.map((x) => `<span class="cn-tab ${x.id === tab.id ? 'on' : ''}" data-tab="${x.id}">${esc(x.title)} <b>${x.rows().length}</b></span>`).join('')}</div>
      <div class="cn-list" tabindex="0">${rows.map((t, i) => row(t, i, pend)).join('')
        || `<div class="empty mut">${!svc ? 'Code notes need the nspace service' : pend ? 'Nothing waits to be sent. A note: right click on the code or Ctrl+Q, W' : tab.kind === 'review' ? 'No review notes for this branch (a plugin collects them: a pull request\'s comments)' : 'No notes on this branch yet: right click on the code or Ctrl+Q, W'}</div>`}</div>
      ${pend && rows.length ? `<div class="cn-bar"><span class="mut grow">${tab.kind === 'review' ? 'your answers to the review wait' : 'the notes wait until you send them'}</span>
        <button class="btn pri" data-a="send">Send all (${rows.length})</button></div>` : ''}
      <div class="cn-keys mut">${pend ? 'Enter: open · Del: delete · E: edit · G: go to the code · ←→ tabs'
        : 'Enter: open · R: resolve / reopen · G: go to the code · ←→ tabs'}</div>`;
    const cur = el.querySelector('.cn-row.sel');
    cur?.scrollIntoView({ block: 'nearest' });
  }
  function row(t, i, pend) {
    const f = first(t);
    const last = (t.messages || []).filter((m) => !m.draft).slice(-1)[0];
    const mark = t.pending ? '✎' : t.status === 'resolved' ? '✓' : '●';
    const text = pend ? (t.messages || []).filter((m) => m.draft).map((m) => m.text).join(' · ') : (f.text || '');
    return `<div class="cn-row ${i === N.sel ? 'sel' : ''} ${t.status === 'resolved' ? 'resolved' : ''}" data-i="${i}">
      <div class="cn-l1"><span class="cn-mark ${t.pending ? 'draft' : ''}">${mark}</span><a href="#" class="cn-where" data-a="go" title="${esc(t.anchor?.path || '')}">${esc(where(t))}</a>
        <span class="mut">${(t.messages || []).length} msg${(t.messages || []).length === 1 ? '' : 's'}${t.pending ? ` · ${t.pending} not sent` : ''}${last?.role === 'agent' ? ' · agent answered' : ''}</span></div>
      <div class="cn-l2">${t.kind === 'review' && f.author ? `<b>${esc(f.author)}:</b> ` : ''}${esc(text.slice(0, 200))}</div></div>`;
  }
  function current() { return tabOf(N.tab).rows()[N.sel]; }
  async function resolve(t) {
    if (!t || !t.sent) return;
    const on = t.status !== 'resolved';
    await call('note_resolve', { thread_id: t.id, resolved: on });
    status(`${where(t)}: ${on ? 'resolved' : 'open again'}`);
    await load();
  }
  async function del(t) {
    if (!t) return;
    const pend = N.tab === 'pending' || N.tab === 'rpending';
    if (!pend) return status('A thread that was sent is not deleted: R resolves it (or opens it again)');
    if (t.sent) {                  // a thread that was sent: only its answers not sent go
      const drafts = (t.messages || []).filter((m) => m.draft);
      if (!await confirmDialog(`Delete ${drafts.length} answer${drafts.length === 1 ? '' : 's'} not sent at ${where(t)}? The thread stays.`, 'Delete')) return;
      for (const m of drafts) await call('note_drop', { thread_id: t.id, mid: m.id });
    } else {
      if (!await confirmDialog(`Delete the note at ${where(t)}? It was not sent.`, 'Delete')) return;
      await call('note_delete', { thread_id: t.id });
    }
    await load();
  }
  async function send() {
    const tab = tabOf(N.tab);
    const n = tab.rows().length;
    if (!n) return;
    const r = await call('notes_send', { pid: S.project, kind: tab.kind });
    toast(`${r.sent} note${r.sent === 1 ? '' : 's'} sent to ${r.session}`);
    N.picked = false;
    await load();
  }
  function setTab(id) { N.tab = id; N.picked = true; N.sel = 0; draw(); }
  function show() { if (N.el && !N.picked) N.tab = defaultTab(); dock.show('code.notes'); setTimeout(() => N.el?.querySelector('.cn-list')?.focus(), 0); }

  dock.register('code.notes', {
    title: 'CodeNotes', area: 'left', switcher: '5', description: 'code notes and review notes of this worktree: the pending ones wait to be sent to the agent',
    create(el) {
      N.el = el;
      el.classList.add('cn');
      el.nsContext = () => {
        const t = current();
        return { panel: 'Code Notes', tab: tabOf(N.tab).title, ...(t ? { selected_note: t.id, at: where(t), kind: t.kind, not_sent: t.pending || 0 } : {}) };
      };
      el.addEventListener('click', (e) => {
        const tb = e.target.closest('[data-tab]');
        if (tb) { setTab(tb.dataset.tab); el.querySelector('.cn-list')?.focus(); return; }
        const r = e.target.closest('.cn-row');
        const a = e.target.closest('[data-a]');
        if (a?.dataset.a === 'send') { e.preventDefault(); send().catch(fail); return; }
        if (r) { N.sel = +r.dataset.i; draw(); el.querySelector('.cn-list')?.focus(); }
        if (a?.dataset.a === 'go') { e.preventDefault(); goTo(current()).catch(fail); return; }
        if (r && e.detail >= 2) openWin(current());
      });
      el.addEventListener('keydown', (e) => {
        const rows = tabOf(N.tab).rows();
        const i = TABS.findIndex((x) => x.id === tabOf(N.tab).id);
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { N.sel = Math.max(0, Math.min(rows.length - 1, N.sel + (e.key === 'ArrowDown' ? 1 : -1))); draw(); }
        else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') setTab(TABS[(i + (e.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length].id);
        else if (e.key === 'Enter' || e.key === 'e' || e.key === 'E') { const t = current(); if (t) openWin(t); }
        else if (e.key === 'Delete') del(current()).catch(fail);
        else if (e.key === 'r' || e.key === 'R') resolve(current()).catch(fail);
        else if (e.key === 'g' || e.key === 'G') goTo(current()).catch(fail);
        else return;
        e.preventDefault(); e.stopPropagation();
        el.querySelector('.cn-list')?.focus();
      });
      draw();
      load().catch(fail);
      return { focus: () => el.querySelector('.cn-list')?.focus(), dispose: () => { N.el = null; } };
    },
  }, null);

  return { load, reload, apply, applyAll, addNote, textMenu, onMarkClick, show, closeWin, diffPath };
}
