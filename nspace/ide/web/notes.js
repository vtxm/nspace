// Code notes (the window; the terminal: tui_notes.py). A note goes on the caret's line or on the selection, in the
// editor or in a diff: a right click on the code, or Ctrl+Q, W. The user's notes and answers do not go to the agent
// at once: they gather (pending) in the Code Notes panel on the left (Ctrl+E, 5) and go all together with "Send".
// The panel's tabs: Pending (not sent yet), Notes (the worktree's threads), Review pending (answers to review notes
// not sent yet), Review (review notes a plugin collected: a pull request's comments). A note shows as a mark left of
// its line; a click opens its window: the whole thread, the messages not sent marked, an answer added. The agent adds
// notes and messages of its own (code_note_add, thread_message). The threads live in the service (threads.py).
// Every note has a number (#N, kept for good), a status and a severity: the agent sets them, the user too (S, I or a
// click on them); A shows only the active ones (not fixed, removed, outdated or withdrawn).
import { renderMarkdown } from './md.js';
const HINT = 'Ctrl+Enter: add · Ctrl+R: say it · Ctrl+G: the code · Ctrl+E: edit · Ctrl+D: delete · Esc: close';

export function initNotes(d) {
  const { call, S, dock, esc, base, toast, fail, confirmDialog, openFile, contextMenu, samePath, runAction, status } = d;
  const N = { data: { code: [], review: [], root: '', statuses: [], severities: [] }, tab: null, picked: false, sel: 0, el: null, win: null, gen: 0,
    active: localStorage.getItem('nspace.notes.active') === '1' };
  const stOf = (t) => (N.data.statuses || []).find((x) => x.id === t.status) || { id: t.status, label: t.status || 'New', active: true };
  const isActive = (t) => stOf(t).active !== false;
  const shown = (list) => (N.active ? list.filter(isActive) : list);
  const TABS = [
    { id: 'pending', title: 'Pending', rows: () => N.data.code.filter((t) => t.pending), kind: 'code' },
    { id: 'notes', title: 'Notes', rows: () => shown(N.data.code.filter((t) => t.sent)), kind: 'code' },
    { id: 'rpending', title: 'Review pending', rows: () => N.data.review.filter((t) => t.pending), kind: 'review' },
    { id: 'review', title: 'Review', rows: () => shown(N.data.review), kind: 'review' },
  ];
  // the number, the severity and the status of a note: badges (a click on them changes them)
  const sevOf = (t) => (N.data.severities || []).find((x) => x.id === t.severity);
  const badges = (t) => {
    const sv = sevOf(t), st = stOf(t);
    return `${t.number ? `<span class="cn-num">#${t.number}</span>` : ''}${sv ? `<a href="#" class="cn-sev sev-${sv.id}" data-a="sev" title="Severity: ${esc(sv.title)} · I">${esc(sv.label)}</a>` : ''}`
      + `<a href="#" class="cn-st st-${esc(st.id)}" data-a="st" title="${esc(st.title || '')}${t.status_by ? ` (set by ${esc(t.status_by)})` : ''} · S">${esc(st.label)}</a>`;
  };
  // the menus: the statuses / the severities, the note's own ticked
  function pick(t, what, at) {
    const list = what === 'st' ? N.data.statuses || [] : [...(N.data.severities || []), { id: '', label: 'None', title: 'no severity' }];
    const cur = what === 'st' ? t.status : t.severity || '';
    contextMenu(list.map((x) => ({ title: `${x.id === cur ? '✓ ' : '   '}${x.label} — ${x.title}`,
      run: () => (what === 'st' ? setStatus(t, x.id) : setSeverity(t, x.id)).then(() => {
        // the keys go on in the list (or in the note's window) after the choice
        (N.win ? N.win.el.querySelector('textarea.nw-new') : N.el?.querySelector('.cn-list'))?.focus({ preventScroll: true });
      }).catch(fail) })), at);
  }
  async function setStatus(t, id) {
    await call('note_status', { thread_id: t.id, status: id });
    status(`#${t.number || ''} ${where(t)}: ${(N.data.statuses || []).find((x) => x.id === id)?.label || id}`);
    await load();
  }
  async function setSeverity(t, id) {
    await call('note_severity', { thread_id: t.id, severity: id || null });
    status(`#${t.number || ''} ${where(t)}: ${id ? (N.data.severities || []).find((x) => x.id === id)?.label : 'no severity'}`);
    await load();
  }
  const atRow = () => { const r = N.el?.querySelector('.cn-row.sel')?.getBoundingClientRect(); return r ? { x: r.left + 24, y: r.bottom } : { x: 200, y: 200 }; };
  function toggleActive() {
    N.active = !N.active;
    localStorage.setItem('nspace.notes.active', N.active ? '1' : '0');
    N.sel = 0; draw();
    status(N.active ? 'Code notes: only the active ones (new, replied, ignored)' : 'Code notes: all');
  }
  const tabOf = (id) => TABS.find((x) => x.id === id) || TABS[1];
  const all = () => [...N.data.code, ...N.data.review];
  const find = (id) => all().find((t) => t.id === id);
  const lineOf = (t) => ((t.anchor?.start?.line ?? -1) + 1);
  const endOf = (t) => ((t.anchor?.end?.line ?? t.anchor?.start?.line ?? -1) + 1);
  // a code note about a review note (review_of): the user talks the comment over with the agent there
  const reviewOf = (t) => (t?.review_of ? N.data.review.find((r) => r.id === t.review_of) : null);
  const aboutIt = (r) => N.data.code.filter((c) => c.review_of === r.id);
  const reviewLink = (t) => { const r = reviewOf(t); return t?.review_of ? `<a href="#" class="cn-rev" data-a="review" data-id="${esc(t.review_of)}" title="The review comment this note talks over${r ? `: ${esc((first(r).text || '').slice(0, 200))}` : ''}">↳ review${r?.number ? ` #${r.number}` : ''}</a>` : ''; };
  // the review note's code note: the newest one about it, or a new one at its place
  function discuss(r) {
    const c = aboutIt(r).sort((x, y) => (y.updated_at || 0) - (x.updated_at || 0))[0];
    if (c) return openWin(c, null, { modal: true });
    const a = r.anchor || {};
    if (!a.path) return toast('This review comment has no place in the code');
    const l = (a.start?.line ?? 0) + 1, e = (a.end?.line ?? a.start?.line ?? 0) + 1;
    openWin(null, { path: a.path, line: l, end_line: e, kind: 'code', review_of: r.id }, { modal: true });
  }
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
    // the tab stays what it is (the default only the first time): a note changed does not carry the user elsewhere
    if (!N.tab || !TABS.find((x) => x.id === N.tab)) N.tab = defaultTab();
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
      if (isActive(t)) m.status = 'open';
      if (t.pending) m.draft = true;
      m.title.push(`${t.number ? `#${t.number} ` : ''}${t.kind === 'review' ? 'Review: ' : ''}${(first(t).text || '').slice(0, 80)}`);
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
    const st = (t) => stOf(t).label, sv = (t) => (sevOf(t) ? ` · ${sevOf(t).label}` : '');
    contextMenu(here.map((t) => ({ title: `${t.number ? `#${t.number} ` : ''}${t.kind === 'review' ? 'Review · ' : ''}${(first(t).text || where(t)).slice(0, 70)}`,
      keys: `${st(t)}${sv(t)}`, run: () => openWin(t) })),
    { x: e?.clientX || 200, y: e?.clientY || 200 }, { title: `${here.length} notes on line ${line}: open one` });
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
  function addNote(kind = 'code') {
    const p = placeHere();
    if (!p) return toast('A code note goes on a line of a file or of a diff: put the caret there (or select the lines)');
    if (S.svc?.state !== 'connected') return toast('Code notes need the nspace service');
    openWin(null, { ...p, kind });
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
    const onSel = !(sel.empty || pos < sel.from || pos > sel.to);
    const items = [{ title: onSel ? 'Add Code Note on the Selection…' : 'Add Code Note…', keys: 'Ctrl+Q, W', run: () => addNote() },
      { title: onSel ? 'Add Review Note on the Selection…' : 'Add Review Note…', run: () => addNote('review') }];
    const here = (t.editor ? ofPath(t.path) : ofPath(diffPath(t), t.diff.side())).filter((x) => lineOf(x) === view.state.doc.lineAt(pos ?? sel.head).number);
    for (const x of here) items.push({ title: `Open Note: ${(first(x).text || '').slice(0, 50)}`, run: () => openWin(x) });
    items.push('-', { title: 'Go to Declaration', keys: 'Ctrl+B', run: () => runAction('definition') },
      { title: 'Find Usages', keys: 'Alt+F7', run: () => runAction('usages') });
    if (t.editor) items.push({ title: 'Annotate with Git Blame', keys: 'Ctrl+Q, L', run: () => runAction('blame') });
    items.push({ title: 'Code Notes Panel', keys: 'Ctrl+E, 5', run: () => show() });
    contextMenu(items, { x: e.clientX, y: e.clientY });
  }

  // ------------------------------------------------------------------ the note's window: the whole thread
  // where the note goes in the code: the shown tab with its file (or its diff's side) - {tab, side, line} | null
  function hostOf(t, place) {
    const tab = S.tabs.get(S.active);
    if (!tab) return null;
    const path = t ? t.anchor?.path : place?.path;
    const side = t ? (t.anchor?.side === 'a' ? 'a' : 'b') : (place?.side === 'a' ? 'a' : 'b');
    const line = t ? endOf(t) : (place?.end_line || place?.line);
    if (!path || !line) return null;
    if (tab.editor && samePath(tab.path, path)) return { tab, line };
    if (tab.diff?.showInline && samePath(diffPath(tab) || '', path)) return { tab, side, line };
    return null;
  }
  // the note: under its line in the code (the lines move apart: it covers none), or in a window of its own (modal:
  // from the panel, or when its file is not the one shown)
  function openWin(t, place = null, how = {}) {
    closeWin();
    const el = document.createElement('div');
    el.className = 'note-win';
    el.tabIndex = -1;
    const host = how.modal ? null : hostOf(t, place);
    let back = null;
    if (host) {
      el.classList.add('inline');
      if (host.tab.editor) host.tab.editor.showInline(host.line, el); else host.tab.diff.showInline(host.side, host.line, el);
    } else {
      back = document.createElement('div');
      back.className = 'note-modal';
      back.appendChild(el);
      back.addEventListener('mousedown', (e) => { if (e.target === back) closeWin(); });
      document.body.appendChild(back);
    }
    const w = { el, id: t?.id || null, place, editing: null, host, back };
    N.win = w;
    const cur = () => (w.id ? find(w.id) : null);
    w.redraw = () => {
      const th = cur();
      if (w.id && !th) { closeWin(); return; }
      const ta = el.querySelector('textarea.nw-new');
      const keep = ta ? ta.value : '';
      const head = th ? `<span class="nw-kind">${th.kind === 'review' ? `Review${th.source ? ` · ${esc(th.source)}` : ''}` : 'Code note'}</span>
          <a href="#" data-a="go" title="${esc(th.anchor?.path || '')}">${esc(where(th))}</a>
          ${badges(th)}${reviewLink(th)}${th.kind === 'review' ? aboutIt(th).map((c) => `<a href="#" class="cn-rev" data-a="note" data-id="${esc(c.id)}" title="A code note about this comment: you and the agent talk it over there">✎ note${c.number ? ` #${c.number}` : ''}</a>`).join('') : ''}<span class="mut">${th.pending ? `${th.pending} not sent` : ''}</span>
          ${th.url ? `<a href="#" data-a="url" title="${esc(th.url)}">↗</a>` : ''}`
        : `<span class="nw-kind">${place.kind === 'review' ? 'New review note' : place.review_of ? 'New code note about a review comment' : 'New code note'}</span>${reviewLink({ review_of: place.review_of })}<span>${esc(place.path ? `${base(place.path)}:${place.line}${place.end_line > place.line ? `-${place.end_line}` : ''}` : '')}</span>
          ${place.side === 'a' ? '<span class="mut">(the old side of the diff)</span>' : ''}`;
      const snippet = th ? th.anchor?.snippet || th.anchor?.selection : place.selection || reviewOf(place)?.anchor?.snippet;
      const rv = !th && reviewOf(place);
      const quote = rv ? `<div class="nw-msg reviewer"><div class="nw-who"><b>${esc(first(rv).author || 'reviewer')}</b> <span class="mut">the review comment</span></div><div class="nw-text md-body nw-md">${renderMarkdown(first(rv).text || '')}</div></div>` : '';
      const msgs = th ? (th.messages || []).map((m) => `<div class="nw-msg ${m.role} ${m.draft ? 'draft' : ''}" data-m="${m.id}">
          <div class="nw-who"><b>${esc(who(m))}</b> <span class="mut">${esc(when(m.created_at))}</span>
            ${m.draft ? `<span class="nw-unsent" title="waits for Send in the Code Notes panel">not sent</span>
              <a href="#" data-a="edit" data-m="${m.id}">edit</a> <a href="#" data-a="drop" data-m="${m.id}">delete</a>` : ''}
            ${m.meta?.url ? `<a href="#" data-a="murl" data-m="${m.id}">↗</a>` : ''}</div>
          ${w.editing === m.id ? `<textarea class="nw-edit">${esc(m.text)}</textarea><div class="btns"><button class="btn" data-a="cancel">Cancel</button><button class="btn pri" data-a="save" data-m="${m.id}">Save</button></div>`
            : m.draft ? `<div class="nw-text">${esc(m.text)}</div>` : `<div class="nw-text md-body nw-md">${renderMarkdown(m.text || '')}</div>`}</div>`).join('') : '';
      el.innerHTML = `<div class="nw-head">${head}<span class="grow"></span><button class="tb" data-a="close" title="Close (Esc)">✕</button></div>
        ${snippet ? `<pre class="nw-code">${esc(String(snippet).replace(/\s+$/, ''))}</pre>` : ''}
        <div class="nw-msgs">${msgs || quote}</div>
        <div class="nw-foot"><textarea class="nw-new" placeholder="${th ? 'An answer… it waits with the other notes until you send them' : place.kind === 'review' ? 'Your review comment… it waits in Review pending until you send them' : 'Your note… it waits with the other notes until you send them'} (Ctrl+R: say it)"></textarea>
          <div class="btns">${th ? '<button class="btn" data-a="st" title="Status">Status…</button><button class="btn" data-a="sev" title="Severity">Severity…</button>' : ''}${th?.kind === 'review' ? `<button class="btn" data-a="discuss" title="A code note about this comment: talk it over with the agent before anything goes to the pull request (Ctrl+Shift+D)">${aboutIt(th).length ? 'Its code note' : 'Discuss with agent'}</button>` : ''}<span class="grow mut nw-hint">${HINT}</span>
          <button class="btn pri" data-a="add">${th ? 'Add answer' : 'Add note'}</button></div></div>`;
      const nt = el.querySelector('textarea.nw-new');
      nt.value = keep;
      const ms = el.querySelector('.nw-msgs');
      ms.scrollTop = ms.scrollHeight;
      (el.querySelector('textarea.nw-edit') || nt).focus();
    };
    el.nsContext = () => {
      const th = cur();
      return th ? { window: 'Code note', note: th.id, number: th.number, kind: th.kind, at: where(th), status: th.status, severity: th.severity || null, messages: (th.messages || []).length, not_sent: th.pending || 0 }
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
        else if (a.dataset.a === 'discuss') discuss(th);
        else if (a.dataset.a === 'review' || a.dataset.a === 'note') { const x = find(a.dataset.id); if (x) openWin(x, null, { modal: true }); else toast('That note is not in this worktree\'s list'); }
        else if (a.dataset.a === 'edit') { w.editing = mid; w.redraw(); }
        else if (a.dataset.a === 'cancel') { w.editing = null; w.redraw(); }
        else if (a.dataset.a === 'save') {
          const text = el.querySelector('textarea.nw-edit').value.trim();
          if (!text) return toast('Empty: to remove the message use delete');
          await call('note_edit', { thread_id: th.id, mid, text });
          w.editing = null; await load();
        } else if (a.dataset.a === 'drop') {
          // the only message of a note not sent: the note itself goes
          if (!th.sent && (th.messages || []).length <= 1) {
            if (!await confirmDialog(`Delete the note at ${where(th)}? It was not sent.`, 'Delete')) return;
            await call('note_delete', { thread_id: th.id });
            closeWin(); await load();
            return;
          }
          if (!await confirmDialog('Delete this message? It was not sent.', 'Delete')) return;
          await call('note_drop', { thread_id: th.id, mid });
          await load();
        } else if (a.dataset.a === 'st' || a.dataset.a === 'sev') {
          const r = a.getBoundingClientRect();
          pick(th, a.dataset.a, { x: r.left, y: r.bottom });
        }
      };
      run().catch(fail);
    });
    // Ctrl+R in the field: the note said aloud. Again: the recording ends, it is recognized and goes into the note by
    // itself (not sent: it waits with the others) - nothing more to do. Esc while recording: the recording is dropped.
    const hint = () => el.querySelector('.nw-hint');
    const voice = async () => {
      if (!w.rec) {
        await call('note_voice_start', {});
        w.rec = true;
        el.classList.add('rec');
        const h = hint(); if (h) { h.innerHTML = '<span class="nw-rec">● Recording…</span> Ctrl+R: done · Esc: cancel'; }
        return;
      }
      w.rec = false;
      const p = w.place ? { path: w.place.path, line: w.place.line, end_line: w.place.end_line, selection: w.place.selection,
        rev: w.place.rev, side: w.place.side, kind: w.place.kind, review_of: w.place.review_of } : null;
      await call('note_voice_stop', { thread_id: w.id, place: p, pid: S.project });
      status('The note is being recognized: it goes into Code Notes by itself');
      closeWin();
    };
    w.voice = () => voice().catch((x) => { w.rec = false; el.classList.remove('rec'); fail(x); });
    w.onClose = () => { if (w.rec) { w.rec = false; call('voice_cancel', {}).catch(() => {}); } };
    el.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && (e.key === 'r' || e.key === 'R' || e.code === 'KeyR')) {
        e.preventDefault(); e.stopPropagation();          // anywhere in the window: into this note, not the session
        w.voice();
        return;
      }
      if (e.key === 'Escape' && w.rec) {
        e.preventDefault(); e.stopPropagation();
        w.rec = false; el.classList.remove('rec');
        call('voice_cancel', {}).catch(fail);
        const h = hint(); if (h) h.textContent = `Recording cancelled · ${HINT}`;
        return;
      }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); if (w.editing) { w.editing = null; w.redraw(); } else closeWin(); }
      else if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
        e.preventDefault(); e.stopPropagation();
        if (e.target.classList.contains('nw-edit')) el.querySelector('[data-a=save]')?.click(); else addText().catch(fail);
      } else if ((e.ctrlKey || e.metaKey) && e.shiftKey && !e.altKey && e.code === 'KeyD' && cur()) {
        e.preventDefault(); e.stopPropagation();   // a review note: its code note; a code note about one: that review note
        const th = cur();
        if (th.kind === 'review') discuss(th); else if (reviewOf(th)) openWin(reviewOf(th), null, { modal: true });
      } else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && ['KeyG', 'KeyE', 'KeyD'].includes(e.code)) {
        // the note's own keys while it has the focus: Ctrl+G its code, Ctrl+E edit / Ctrl+D delete the last message
        // not sent (the IDE's Ctrl+G / Ctrl+E / Ctrl+D wait)
        e.preventDefault(); e.stopPropagation();
        const a = { KeyG: 'go', KeyE: 'edit', KeyD: 'drop' }[e.code];
        const all = el.querySelectorAll(a === 'go' ? '.nw-head [data-a=go]' : `.nw-msgs [data-a=${a}]`);
        if (all.length) all[all.length - 1].click();
        else if (a !== 'go') toast('No message here that was not sent: only those change');
        return;
      }
      e.stopPropagation();              // the IDE's keys stay out of the text
    });
    async function addText() {
      const ta = el.querySelector('textarea.nw-new');
      const text = ta.value.trim();
      if (!text) return;
      if (w.id) { await call('note_message', { thread_id: w.id, text }); N.selId = w.id; }
      else {
        const p = w.place;
        const r = await call('note_new', { pid: S.project, path: p.path, line: p.line, end_line: p.end_line, text, selection: p.selection, rev: p.rev, side: p.side, kind: p.kind || 'code', review_of: p.review_of || null });
        w.id = r.id; w.place = null;
      }
      ta.value = '';
      await load();
      status('Note added: it waits in Code Notes → Pending until you send them (Ctrl+E, 5)');
      closeWin();                       // added: the note gets out of the way
    }
    w.redraw();
  }
  function closeWin() {
    const w = N.win;
    if (!w) return;
    N.win = null;
    w.onClose?.();
    try {
      if (w.host?.tab.editor) w.host.tab.editor.showInline(0, null);
      else if (w.host?.tab.diff) w.host.tab.diff.showInline(w.host.side, 0, null);
    } catch (e) { console.error('note', e); }
    w.el.remove(); w.back?.remove();
    const tab = S.tabs.get(S.active);
    (tab?.editor || tab?.diff)?.focus();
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
    // the chosen note stays chosen where it is now (the rows are by number: it does not move); gone - the row in its place
    const was = N.selId ? rows.findIndex((t) => t.id === N.selId) : -1;
    if (was >= 0) N.sel = was;
    N.sel = Math.max(0, Math.min(N.sel, rows.length - 1));
    N.selId = rows[N.sel]?.id || null;
    const pend = tab.id === 'pending' || tab.id === 'rpending';
    const svc = S.svc?.state === 'connected';
    const had = el.contains(document.activeElement);          // a redraw keeps the keys in the list
    el.innerHTML = `<div class="cn-tabs">${TABS.map((x) => `<span class="cn-tab ${x.id === tab.id ? 'on' : ''}" data-tab="${x.id}">${esc(x.title)} <b>${x.rows().length}</b></span>`).join('')}
        <span class="cn-tab cn-active ${N.active ? 'on' : ''}" data-a="active" title="Only the active notes: not fixed, removed, outdated or withdrawn · A">Active only</span></div>
      <div class="cn-list" tabindex="0">${rows.map((t, i) => row(t, i, pend)).join('')
        || `<div class="empty mut">${!svc ? 'Code notes need the nspace service' : pend ? 'Nothing waits to be sent. A note: right click on the code or Ctrl+Q, W' : N.active ? 'No active notes here (A: show all)' : tab.kind === 'review' ? 'No review notes for this branch (a plugin collects them: a pull request\'s comments)' : 'No notes on this branch yet: right click on the code or Ctrl+Q, W'}</div>`}</div>
      ${sendBar()}
      <div class="cn-keys mut">${pend ? 'Enter / double click: open · Del or ✕: delete · G: go to the code · ←→ tabs'
        : 'Enter / double click: open · S: status · I: severity · A: active only · G: go to the code · ←→ tabs'}</div>`;
    const list = el.querySelector('.cn-list');
    if (list) list.scrollTop = N.scroll || 0;                // a redraw keeps the list where it was
    list?.addEventListener('scroll', () => { N.scroll = list.scrollTop; });
    if (had) list?.focus({ preventScroll: true });
    reveal();
  }
  // the chosen row: only the marks move (no redraw: the list stays put), and it is brought into sight only if it is
  // not in sight - by as little as it takes
  function reveal() {
    const list = N.el?.querySelector('.cn-list');
    const r = list?.querySelector('.cn-row.sel');
    if (!list || !r) return;
    const top = r.offsetTop, bottom = top + r.offsetHeight;          // the list is the rows' offset parent
    if (top < list.scrollTop) list.scrollTop = top;
    else if (bottom > list.scrollTop + list.clientHeight) list.scrollTop = Math.min(top, bottom - list.clientHeight);
    N.scroll = list.scrollTop;
  }
  function select(i) {
    const rows = tabOf(N.tab).rows();
    N.sel = Math.max(0, Math.min(rows.length - 1, i));
    N.selId = rows[N.sel]?.id || null;
    N.el?.querySelectorAll('.cn-row').forEach((r) => r.classList.toggle('sel', +r.dataset.i === N.sel));
    reveal();
  }
  function row(t, i, pend) {
    const f = first(t);
    const last = (t.messages || []).filter((m) => !m.draft).slice(-1)[0];
    const mark = t.pending ? '✎' : !isActive(t) ? '✓' : '●';
    const text = pend ? (t.messages || []).filter((m) => m.draft).map((m) => m.text).join(' · ') : (f.text || '');
    const x = pend ? '<button class="cn-x" data-a="x" title="Delete (asked first) · Del">✕</button>' : '';
    return `<div class="cn-row ${i === N.sel ? 'sel' : ''} ${!isActive(t) ? 'resolved' : ''}" data-i="${i}">
      <div class="cn-l1"><span class="cn-mark ${t.pending ? 'draft' : ''}">${mark}</span>${badges(t)}${reviewLink(t)}${t.kind === 'review' && aboutIt(t).length ? `<span class="cn-rev" title="${aboutIt(t).length} code note(s) about it">✎${aboutIt(t).length}</span>` : ''}<a href="#" class="cn-where" data-a="go" title="${esc(t.anchor?.path || '')}">${esc(where(t))}</a>
        <span class="mut">${(t.messages || []).length} msg${(t.messages || []).length === 1 ? '' : 's'}${t.pending ? ` · ${t.pending} not sent` : ''}${last?.role === 'agent' ? ' · agent answered' : ''}</span><span class="grow"></span>${x}</div>
      <div class="cn-l2 ${pend ? '' : 'md-body nw-md'}">${t.kind === 'review' && f.author ? `<b>${esc(f.author)}:</b> ` : ''}${pend ? esc(text.slice(0, 2000)) : renderMarkdown(text.slice(0, 2000))}</div></div>`;
  }
  // what waits to be sent, on every tab (not only on Pending): a button for each kind, saying what goes where - the
  // code notes, or the answers to the review notes (both to the project's agent session)
  function sendBar() {
    const code = TABS[0].rows().length, review = TABS[2].rows().length;
    if (!code && !review) return '';
    const b = (k, n, what, title) => `<button class="btn ${k === tabOf(N.tab).kind || !(code && review) ? 'pri' : ''}" data-a="send" data-k="${k}" title="${title}">Send ${what} (${n}) → agent</button>`;
    return `<div class="cn-bar"><span class="mut grow">not sent yet</span>`
      + (code ? b('code', code, 'code notes', 'Your code notes not sent yet (Pending), to the project\'s agent session') : '')
      + (review ? b('review', review, 'review answers', 'Your answers to the review notes not sent yet (Review pending), to the project\'s agent session') : '')
      + '</div>';
  }
  function current() { return tabOf(N.tab).rows()[N.sel]; }
  async function del(t) {
    if (!t) return;
    const pend = N.tab === 'pending' || N.tab === 'rpending';
    if (!pend) return status('A note that was sent is not deleted: S sets its status (withdrawn, fixed, …)');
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
  async function send(kind) {
    kind = kind || tabOf(N.tab).kind;
    const n = (kind === 'review' ? TABS[2] : TABS[0]).rows().length;
    if (!n) return;
    const r = await call('notes_send', { pid: S.project, kind });
    toast(`${r.sent} ${kind === 'review' ? 'review answer' : 'code note'}${r.sent === 1 ? '' : 's'} sent to ${r.session}`);
    if (N.tab === (kind === 'review' ? 'rpending' : 'pending')) {   // its tab is empty now: the tab with what is left
      N.picked = false;
      N.tab = null;
    }                                                               // sent from another tab: the user stays there
    await load();
  }
  function setTab(id) { N.tab = id; N.picked = true; N.sel = 0; N.selId = null; N.scroll = 0; draw(); }
  function show() { if (N.el && !N.picked) N.tab = defaultTab(); dock.show('code.notes'); setTimeout(() => N.el?.querySelector('.cn-list')?.focus(), 0); }

  dock.register('code.notes', {
    title: 'CodeNotes', area: 'left', switcher: '5', description: 'code notes and review notes of this worktree: the pending ones wait to be sent to the agent',
    create(el) {
      N.el = el;
      el.classList.add('cn');
      el.nsContext = () => {
        const t = current();
        return { panel: 'Code Notes', tab: tabOf(N.tab).title, active_only: N.active, ...(t ? { selected_note: t.id, number: t.number, status: t.status, severity: t.severity || null, at: where(t), kind: t.kind, not_sent: t.pending || 0 } : {}) };
      };
      el.addEventListener('click', (e) => {
        const tb = e.target.closest('[data-tab]');
        if (tb) { setTab(tb.dataset.tab); el.querySelector('.cn-list')?.focus(); return; }
        const r = e.target.closest('.cn-row');
        const a = e.target.closest('[data-a]');
        if (a?.dataset.a === 'send') { e.preventDefault(); send(a.dataset.k).catch(fail); return; }
        if (a?.dataset.a === 'active') { e.preventDefault(); toggleActive(); return; }
        if (r) { select(+r.dataset.i); el.querySelector('.cn-list')?.focus({ preventScroll: true }); }
        if (a?.dataset.a === 'x') { e.preventDefault(); del(current()).catch(fail); return; }
        if (a?.dataset.a === 'st' || a?.dataset.a === 'sev') { e.preventDefault(); const q = a.getBoundingClientRect(); pick(current(), a.dataset.a, { x: q.left, y: q.bottom }); return; }
        if (a?.dataset.a === 'go') { e.preventDefault(); goTo(current()).catch(fail); return; }
        if (a?.dataset.a === 'review') { e.preventDefault(); const x = find(a.dataset.id); if (x) openWin(x, null, { modal: true }); return; }
        if (r && e.detail >= 2) openWin(current(), null, { modal: true });
      });
      el.addEventListener('keydown', (e) => {
        const rows = tabOf(N.tab).rows();
        const i = TABS.findIndex((x) => x.id === tabOf(N.tab).id);
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') select(N.sel + (e.key === 'ArrowDown' ? 1 : -1));
        else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') setTab(TABS[(i + (e.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length].id);
        else if (e.key === 'Enter' || e.key === 'e' || e.key === 'E') { const t = current(); if (t) openWin(t, null, { modal: true }); }
        else if (e.key === 'Delete') del(current()).catch(fail);
        else if ((e.key === 's' || e.key === 'S') && current()) pick(current(), 'st', atRow());
        else if ((e.key === 'i' || e.key === 'I') && current()) pick(current(), 'sev', atRow());
        else if ((e.key === 'd' || e.key === 'D') && !e.ctrlKey && !e.metaKey && current()) {
          const t = current();                  // D: a review note's code note (talk it over with the agent); a code note's review note
          if (t.kind === 'review') discuss(t); else if (reviewOf(t)) openWin(reviewOf(t), null, { modal: true }); else return;
        }
        else if (e.key === 'a' || e.key === 'A') toggleActive();
        else if (e.key === 'g' || e.key === 'G') goTo(current()).catch(fail);
        else return;
        e.preventDefault(); e.stopPropagation();
        el.querySelector('.cn-list')?.focus({ preventScroll: true });
      });
      draw();
      load().catch(fail);
      return { focus: () => el.querySelector('.cn-list')?.focus(), dispose: () => { N.el = null; } };
    },
  }, null);

  // a note said aloud has been recognized: it is in the list now
  function dictated(d) {
    if (d.error) return toast(`The note: ${d.error}`);
    if (!d.text) return status(d.skipped === 'too short' ? 'The recording was too short: no note' : 'No speech recognized: no note');
    status(`Note: “${d.text.slice(0, 80)}” - it waits in Code Notes until you send them`);
    load().catch(fail);
  }
  // Ctrl+R while a note's window is shown (the focus anywhere, even out of it): said into that note, as its field
  // promises - not to the agent's session. True: taken.
  function winVoice(sessionRecording = false) {
    if (!N.win?.voice || !N.win.el.isConnected || (sessionRecording && !N.win.rec)) return false;
    N.win.voice();
    return true;
  }
  return { load, reload, apply, applyAll, addNote, textMenu, onMarkClick, show, closeWin, diffPath, dictated, winVoice };
}
