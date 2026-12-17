// nspace for VS Code: discuss code with an agent session through comment threads, talk to it by voice,
// and watch exec-visualizer scenarios beside the editor.
//
// - Comment on any line (the "+" in the gutter); "Add to batch" keeps the comment as a draft.
//   "nspace: Send batch" sends all drafts as one message to the chosen session; its answers come back per thread
//   (event thread.reply). Threads live in the service (<user data>/threads/<repo>/<branch>/, nothing in the
//   project); unsent drafts in VS Code's workspaceState. Threads are re-anchored after edits.
// - "nspace: Talk" (Ctrl+Alt+Space) toggles push-to-talk; where you look (file, line, symbol, selection) goes along.
// - The service may ask to open a visualization (event viz.open) or a new Claude session link (agent.open_url).
'use strict';
const vscode = require('vscode');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { Client } = require('./src/client');
const { DraftStore } = require('./src/store');
const { capture, relocate, shift } = require('./src/anchors');

const S = {
  client: null, fe: null, controller: null, store: null, root: null, git: null,
  branch: 'detached', rev: null, data: { threads: [] }, live: new Map(),   // thread id -> {vs, t}
  status: null, talking: false, viz: null, vizReady: false, vizPending: null, output: null,
};
const cfg = () => vscode.workspace.getConfiguration('nspace');
const log = (m) => S.output && S.output.appendLine(`[${new Date().toLocaleTimeString()}] ${m}`);
const rel = (uri) => path.relative(S.root, uri.fsPath).split(path.sep).join('/');
const newId = () => 't-' + crypto.randomBytes(5).toString('hex');

class Comment {
  constructor(m) {
    this.body = new vscode.MarkdownString(m.text);
    this.mode = vscode.CommentMode.Preview;
    this.author = { name: m.role === 'agent' ? 'agent' : 'you' };
    this.label = m.role === 'user' ? (m.state === 'draft' ? 'draft' : m.state === 'sent' ? 'sent' : undefined) : undefined;
    this.contextValue = m.state === 'draft' ? 'draft' : '';
    this.timestamp = m.ts ? new Date(m.ts) : undefined;
  }
}

// ---------------------------------------------------------------------------------------------- activation
async function activate(context) {
  S.output = vscode.window.createOutputChannel('nspace');
  const folder = (vscode.workspace.workspaceFolders || [])[0];
  S.root = folder ? folder.uri.fsPath : null;
  S.status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  S.status.command = 'nspace.sendBatch';
  context.subscriptions.push(S.output, S.status);

  S.controller = vscode.comments.createCommentController('nspace', 'nspace: agent discussion');
  S.controller.commentingRangeProvider = { provideCommentingRanges: (doc) => doc.uri.scheme === 'file' ? [new vscode.Range(0, 0, Math.max(0, doc.lineCount - 1), 0)] : [] };
  S.controller.options = { prompt: 'Ask the agent about this code…', placeHolder: 'Add to the batch (sent with "nspace: Send batch")' };
  context.subscriptions.push(S.controller);

  const cmd = (id, fn) => context.subscriptions.push(vscode.commands.registerCommand(id, (...a) => fn(...a).catch((e) => vscode.window.showErrorMessage(`nspace: ${e.message}`))));
  cmd('nspace.reply', addDraft);
  cmd('nspace.sendBatch', sendBatch);
  cmd('nspace.chooseSession', chooseSession);
  cmd('nspace.resolve', (t) => setStatus(t, 'resolved'));
  cmd('nspace.reopen', (t) => setStatus(t, 'open'));
  cmd('nspace.deleteDraft', deleteDraft);
  cmd('nspace.talk', talk);
  cmd('nspace.showVisualization', pickVisualization);
  cmd('nspace.newSession', newSession);
  cmd('nspace.reconnect', connect);

  S.drafts = new DraftStore(context.workspaceState);
  await connect();
  if (S.root) {
    await initGit(context);
    await loadBranch();
  }
  context.subscriptions.push(
    vscode.workspace.onDidOpenTextDocument(materialize),
    vscode.workspace.onDidChangeTextDocument(onEdit),
    vscode.workspace.onDidSaveTextDocument(onSave),
    vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration('nspace.url') || e.affectsConfiguration('nspace.token')) connect(); }),
    // the agent's editor commands go to the window the user is in
    vscode.window.onDidChangeWindowState((st) => heartbeat(st.focused)),
  );
  const beat = setInterval(() => heartbeat(), 60000);
  context.subscriptions.push({ dispose: () => clearInterval(beat) });
  updateStatus();
}

function deactivate() { if (S.client) S.client.stop(); }

async function connect() {
  if (S.client) S.client.stop();
  S.client = new Client(cfg().get('url'), cfg().get('token'));
  try {
    const fe = await S.client.post('/api/frontends/register', {
      id: S.fe, kind: 'vscode', name: vscode.workspace.name || 'vscode',
      capabilities: ['threads', 'voice', 'visualizer', 'open_url', 'editor'],
      commands: ['editor.state', 'editor.show', 'editor.clear'],
      focused: vscode.window.state.focused,
      meta_schema: { workspace: 'string', branch: 'string', rev: 'string', language: 'string' },
    });
    S.fe = fe.id;
    log(`registered as ${fe.id}`);
  } catch (e) {
    log(`service unavailable: ${e.message}`);
  }
  S.client.events(`frontend=${encodeURIComponent(S.fe || '')}&topics=thread.*,batch.*,viz.open,agent.open_url,speech.*,frontend.command`, onEvent,
    (ok) => { S.connected = ok; updateStatus(); });
}

// ---------------------------------------------------------------------------------------------- git / branch
async function initGit(context) {
  const ext = vscode.extensions.getExtension('vscode.git');
  if (!ext) return;
  const api = (await ext.activate()).getAPI(1);
  const pick = () => api.repositories.find((r) => S.root.startsWith(r.rootUri.fsPath)) || api.repositories[0];
  const refresh = () => {
    const repo = pick();
    if (!repo || !repo.state.HEAD) return;
    const branch = repo.state.HEAD.name || `detached-${(repo.state.HEAD.commit || '').slice(0, 8)}`;
    S.rev = repo.state.HEAD.commit || null;
    if (branch !== S.branch) { S.branch = branch; if (S.ready) loadBranch(); }
  };
  S.git = api;
  context.subscriptions.push(api.onDidOpenRepository((r) => context.subscriptions.push(r.state.onDidChange(refresh))));
  api.repositories.forEach((r) => context.subscriptions.push(r.state.onDidChange(refresh)));
  refresh();
}

// The threads of this repository and branch come from the service; drafts are merged in from workspaceState.
async function loadBranch() {
  S.ready = true;
  for (const { vs } of S.live.values()) vs.dispose();
  S.live.clear();
  let rows = [];
  try {
    const q = new URLSearchParams({ workspace: S.root, branch: S.branch, messages: '1', limit: '500' });
    rows = await S.client.get(`/api/threads?${q}`);
  } catch (e) {
    log(`threads unavailable: ${e.message}`);
  }
  const drafts = S.drafts.get(S.branch);
  S.data = { threads: rows.map((t) => {
    const answered = new Set(t.messages.filter((m) => m.role === 'agent').map((m) => m.batch_id));
    const messages = t.messages.map((m) => ({ role: m.role, text: m.text, ts: m.created_at * 1000, batch: m.batch_id,
      state: m.role === 'user' ? (answered.has(m.batch_id) ? 'answered' : 'sent') : undefined }));
    for (const d of drafts[t.id] || []) messages.push({ role: 'user', text: d.text, ts: d.ts, state: 'draft' });
    return { id: t.id, file: (t.anchor || {}).file, anchor: t.anchor || {}, status: t.status, session: t.session_id, messages };
  }) };
  vscode.workspace.textDocuments.forEach(materialize);
  updateStatus();
}

// only the drafts are stored here; everything else is already in the service
function save() {
  const drafts = {};
  for (const t of S.data.threads) {
    const ds = t.messages.filter((m) => m.state === 'draft').map((m) => ({ text: m.text, ts: m.ts }));
    if (ds.length) drafts[t.id] = ds;
  }
  if (S.drafts) S.drafts.set(S.branch, drafts);
  updateStatus();
}

function pushAnchor(t) {
  S.client.post(`/api/threads/${t.id}/anchor`, { anchor: { ...t.anchor, file: t.file } }).catch(() => {});
}

// ---------------------------------------------------------------------------------------------- threads in the editor
function materialize(doc) {
  if (!S.root || doc.uri.scheme !== 'file' || !doc.uri.fsPath.startsWith(S.root)) return;
  const file = rel(doc.uri);
  const lines = doc.getText().split(/\r?\n/);
  for (const t of S.data.threads.filter((x) => x.file === file && !S.live.has(x.id))) {
    const found = relocate(lines, t.anchor);
    const range = found ? new vscode.Range(found.start.line, 0, found.end.line, 0)
      : new vscode.Range(Math.min(t.anchor.start.line, doc.lineCount - 1), 0, Math.min(t.anchor.end.line, doc.lineCount - 1), 0);
    if (found && found.moved) { Object.assign(t.anchor, capture(lines, found.start.line, found.end.line)); pushAnchor(t); }
    t.outdated = !found;
    show(doc.uri, range, t);
  }
}

function show(uri, range, t) {
  const vs = S.controller.createCommentThread(uri, range, t.messages.map((m) => new Comment(m)));
  vs.contextValue = t.status === 'resolved' ? 'resolved' : 'open';
  vs.label = (t.outdated ? '(the code changed) ' : '') + (t.status === 'resolved' ? 'resolved' : 'agent discussion');
  vs.collapsibleState = t.status === 'resolved' ? vscode.CommentThreadCollapsibleState.Collapsed : vscode.CommentThreadCollapsibleState.Expanded;
  vs._nspace = t.id;
  S.live.set(t.id, { vs, t });
  return vs;
}

function rerender(id) {
  const e = S.live.get(id);
  if (!e) return;
  e.vs.comments = e.t.messages.map((m) => new Comment(m));
  e.vs.contextValue = e.t.status === 'resolved' ? 'resolved' : 'open';
  e.vs.label = (e.t.outdated ? '(the code changed) ' : '') + (e.t.status === 'resolved' ? 'resolved' : 'agent discussion');
}

async function symbolAt(doc, pos) {
  try {
    const syms = await vscode.commands.executeCommand('vscode.executeDocumentSymbolProvider', doc.uri) || [];
    const chain = [];
    let level = syms;
    for (;;) {
      const s = level.find((x) => x.range && x.range.contains(pos));
      if (!s) break;
      chain.push(s.name);
      level = s.children || [];
    }
    return chain.join('.') || undefined;
  } catch (e) { return undefined; }
}

async function addDraft(reply) {
  const vs = reply.thread;
  let id = vs._nspace;
  let entry = id && S.live.get(id);
  if (!entry) {                         // a new thread from the gutter "+"
    const doc = await vscode.workspace.openTextDocument(vs.uri);
    const lines = doc.getText().split(/\r?\n/);
    const anchor = capture(lines, vs.range.start.line, vs.range.end.line);
    anchor.symbol = await symbolAt(doc, vs.range.start);
    const ed = vscode.window.visibleTextEditors.find((e) => e.document === doc);
    if (ed && !ed.selection.isEmpty && vs.range.contains(ed.selection)) anchor.selection = doc.getText(ed.selection);
    id = newId();
    const t = { id, file: rel(vs.uri), anchor, rev: S.rev, branch: S.branch, status: 'open', created: Date.now(), messages: [] };
    anchor.file = t.file; anchor.rev = S.rev; anchor.branch = S.branch;
    // the thread exists in the service from its first draft; the draft itself stays local until it is sent
    await S.client.post('/api/threads', { id, anchor, workspace: S.root, branch: S.branch, frontend: S.fe });
    S.data.threads.push(t);
    vs._nspace = id;
    vs.contextValue = 'open';
    vs.label = 'agent discussion';
    S.live.set(id, { vs, t });
    entry = S.live.get(id);
  }
  entry.t.messages.push({ role: 'user', text: reply.text, ts: Date.now(), state: 'draft' });
  rerender(id);
  save();
}

async function deleteDraft(comment) {
  for (const { t } of S.live.values()) {
    const i = t.messages.findIndex((m) => m.state === 'draft' && m.text === comment.body.value);
    if (i >= 0) { t.messages.splice(i, 1); rerender(t.id); save(); return; }
  }
}

function drafts() {
  const out = [];
  for (const t of S.data.threads) for (const m of t.messages) if (m.state === 'draft') out.push({ t, m });
  return out;
}

async function session(force) {
  let s = force ? null : S.session || cfg().get('session');
  if (!s) s = await chooseSession();
  return s;
}

async function chooseSession() {
  const rows = await S.client.get('/api/agent/sessions?limit=40');
  const items = rows.map((r) => ({ label: r.name || '(unnamed)', description: r.cwd || '', detail: `${r.id} · ${r.status || ''}`, id: r.id }));
  items.unshift({ label: '$(add) New Claude session…', id: '__new' });
  const p = await vscode.window.showQuickPick(items, { placeHolder: 'Which agent session gets the batch / voice?', matchOnDetail: true });
  if (!p) return null;
  if (p.id === '__new') { await newSession(); return null; }
  S.session = p.id;
  updateStatus();
  return p.id;
}

async function newSession() {
  const prompt = await vscode.window.showInputBox({ prompt: 'Prompt for the new Claude session (optional)' });
  if (prompt === undefined) return;
  const r = await S.client.post('/api/agent/new', { prompt, folder: S.root || '', frontend: S.fe });
  await vscode.env.openExternal(vscode.Uri.parse(r.url));
}

async function sendBatch() {
  const ds = drafts();
  if (!ds.length) { vscode.window.showInformationMessage('nspace: no drafts to send'); return; }
  const sess = await session();
  if (!sess) return;
  const byThread = new Map();
  for (const { t, m } of ds) {
    const it = byThread.get(t.id) || { thread_id: t.id, anchor: { ...t.anchor, file: t.file, branch: t.branch, rev: t.rev }, texts: [] };
    it.texts.push(m.text);
    byThread.set(t.id, it);
  }
  const items = [...byThread.values()].map((it) => ({ thread_id: it.thread_id, anchor: it.anchor, text: it.texts.join('\n\n') }));
  const lang = vscode.window.activeTextEditor ? vscode.window.activeTextEditor.document.languageId : undefined;
  const r = await S.client.post('/api/batches', { session: sess, frontend: S.fe, items,
    meta: { workspace: S.root, workspace_name: vscode.workspace.name, branch: S.branch, rev: S.rev, language: lang } });
  for (const { t, m } of ds) { m.state = 'sent'; m.batch = r.id; t.session = r.session_id; rerender(t.id); }
  save();
  log(`batch ${r.id}: ${items.length} thread(s) -> ${r.session_id}`);
  vscode.window.setStatusBarMessage(`nspace: sent ${items.length} thread(s)`, 4000);
}

async function setStatus(vs, status) {
  const e = S.live.get(vs._nspace);
  if (!e) return;
  e.t.status = status;
  rerender(e.t.id);
  vs.collapsibleState = status === 'resolved' ? vscode.CommentThreadCollapsibleState.Collapsed : vscode.CommentThreadCollapsibleState.Expanded;
  save();
  S.client.post(`/api/threads/${e.t.id}/status`, { status }).catch(() => {});
}

// keep anchors in place while the file is edited
function onEdit(ev) {
  if (!S.root || ev.document.uri.scheme !== 'file') return;
  const file = rel(ev.document.uri);
  for (const { vs, t } of S.live.values()) {
    if (t.file !== file) continue;
    let r = { start: { line: vs.range.start.line }, end: { line: vs.range.end.line } };
    for (const ch of ev.contentChanges) {
      const added = ch.text.split(/\r?\n/).length;
      r = shift(r, ch.range.start.line, ch.range.end.line, added);
      if (r.dirty) t.dirty = true;
    }
    if (r.start.line !== vs.range.start.line || r.end.line !== vs.range.end.line) {
      vs.range = new vscode.Range(r.start.line, 0, r.end.line, 0);
      t.anchor.start = r.start; t.anchor.end = r.end;
    }
  }
}

function onSave(doc) {
  if (!S.root || doc.uri.scheme !== 'file') return;
  const file = rel(doc.uri);
  const lines = doc.getText().split(/\r?\n/);
  let changed = false;
  for (const { vs, t } of S.live.values()) {
    if (t.file !== file) continue;
    const sym = t.anchor.symbol, sel = t.anchor.selection;
    Object.assign(t.anchor, capture(lines, vs.range.start.line, vs.range.end.line), { symbol: sym, selection: sel });
    t.dirty = false;
    changed = true;
    pushAnchor(t);
  }
  if (changed) save();
}

// ---------------------------------------------------------------------------------------------- events
function onEvent(ev) {
  const d = ev.data || {};
  switch (ev.topic) {
    case 'thread.reply': {
      const t = S.data.threads.find((x) => x.id === d.thread_id);
      if (!t) return;
      t.messages.push({ role: 'agent', text: d.text, ts: Date.now(), batch: d.batch_id });
      for (const m of t.messages) if (m.state === 'sent' && (!d.batch_id || m.batch === d.batch_id)) m.state = 'answered';
      rerender(t.id);
      save();
      vscode.window.setStatusBarMessage(`nspace: the agent answered on ${t.file}:${t.anchor.start.line + 1}`, 5000);
      break;
    }
    case 'batch.answered':
      log(`batch ${d.id} answered`);
      break;
    case 'frontend.command':
      if (d.frontend === S.fe) runCommand(d);
      break;
    case 'viz.open':
      openVisualization(d.id, d.viewer, d.step).catch((e) => log(`viz: ${e.message}`));
      break;
    case 'agent.open_url':
      if (!d.opened_by_service && d.url) {
        vscode.window.showInformationMessage(`nspace: open a new Claude session${d.ticket ? ' for ' + d.ticket : ''}?`, 'Open')
          .then((a) => { if (a) vscode.env.openExternal(vscode.Uri.parse(d.url)); });
      }
      break;
    case 'speech.listening': S.status.text = '$(mic-filled) listening…'; break;
    case 'speech.transcribed': vscode.window.setStatusBarMessage(`nspace heard: ${d.text || '(nothing)'}`, 6000); updateStatus(); break;
    case 'speech.speaking': S.status.text = '$(unmute) speaking'; setTimeout(updateStatus, 4000); break;
    default: break;
  }
}

function updateStatus() {
  if (!S.status) return;
  const n = drafts().length;
  const sess = S.session || cfg().get('session');
  S.status.text = `${S.connected ? '$(comment-discussion)' : '$(debug-disconnect)'} nspace${n ? ` · ${n} draft(s) → send` : ''}${S.talking ? ' · $(mic-filled)' : ''}`;
  S.status.tooltip = `session: ${sess || 'not chosen'}\nbranch: ${S.branch}\nclick: send the batch`;
  S.status.show();
}

// ---------------------------------------------------------------------------------------------- voice
async function lookContext() {
  const ed = vscode.window.activeTextEditor;
  if (!ed) return {};
  const doc = ed.document, pos = ed.selection.active;
  const wr = doc.getWordRangeAtPosition(pos);
  const vis = ed.visibleRanges[0];
  return {
    file: S.root && doc.uri.fsPath.startsWith(S.root) ? rel(doc.uri) : doc.uri.fsPath,
    line: pos.line, column: pos.character, line_text: doc.lineAt(pos.line).text,
    word: wr ? doc.getText(wr) : undefined,
    selection: ed.selection.isEmpty ? undefined : doc.getText(ed.selection).slice(0, 2000),
    symbol: await symbolAt(doc, pos),
    visible: vis ? [vis.start.line, vis.end.line] : undefined,
    extra: { language: doc.languageId, branch: S.branch },
  };
}

async function talk() {
  const sess = await session();
  if (!sess) return;
  if (!S.talking) {
    await S.client.post('/api/p/speech/listen/start', { session: sess, frontend: S.fe, context: await lookContext() });
    S.talking = true;
  } else {
    S.talking = false;
    await S.client.post('/api/p/speech/listen/stop', { session: sess, context: await lookContext() });
  }
  updateStatus();
}

// ---------------------------------------------------------------------------------------------- the agent drives the editor
// Commands from the service (event frontend.command). Each one finishes before its result is sent, so the agent's
// "scroll, select, then speak" happens in that order.
function heartbeat(focused) {
  if (!S.client || !S.fe) return;
  const body = focused === undefined ? { focused: vscode.window.state.focused } : { focused };
  S.client.post(`/api/frontends/${S.fe}/heartbeat`, body).catch((e) => { if (/unknown frontend/.test(e.message)) connect(); });
}

const highlights = new Map();       // id -> {type, timer}
const KIND_STYLE = {
  focus: { backgroundColor: 'rgba(255, 200, 70, 0.22)', border: '1px solid rgba(255, 200, 70, 0.7)', overviewRulerColor: 'rgba(255, 200, 70, 0.9)' },
  info: { backgroundColor: 'rgba(90, 160, 255, 0.18)', border: '1px solid rgba(90, 160, 255, 0.6)', overviewRulerColor: 'rgba(90, 160, 255, 0.9)' },
  warning: { backgroundColor: 'rgba(255, 110, 80, 0.2)', border: '1px solid rgba(255, 110, 80, 0.7)', overviewRulerColor: 'rgba(255, 110, 80, 0.9)' },
};

function clearHighlight(id) {
  const ids = id ? [id] : [...highlights.keys()];
  for (const k of ids) {
    const h = highlights.get(k);
    if (!h) continue;
    clearTimeout(h.timer);
    h.type.dispose();
    highlights.delete(k);
  }
  return ids.length;
}

async function resolveUri(file) {
  if (!file) {
    const ed = vscode.window.activeTextEditor;
    if (!ed) throw new Error('no file given and no active editor');
    return ed.document.uri;
  }
  if (path.isAbsolute(file)) return vscode.Uri.file(file);
  for (const f of vscode.workspace.workspaceFolders || []) {
    const p = path.join(f.uri.fsPath, file);
    if (fs.existsSync(p)) return vscode.Uri.file(p);
  }
  const found = await vscode.workspace.findFiles(`**/${file}`, '**/node_modules/**', 1);
  if (!found.length) throw new Error(`file not found: ${file}`);
  return found[0];
}

async function resolveSymbol(symbol) {
  const parts = symbol.replace('#', '.').split('.');
  const name = parts[parts.length - 1].split('(')[0];
  const syms = await vscode.commands.executeCommand('vscode.executeWorkspaceSymbolProvider', name) || [];
  const container = parts.slice(0, -1).join('.');
  const hit = syms.find((x) => x.name === name && (!container || (x.containerName || '').endsWith(container))) || syms.find((x) => x.name === name);
  if (!hit) throw new Error(`symbol not found: ${symbol}`);
  return hit.location;
}

async function editorShow(a) {
  let uri, start, end;
  if (a.symbol && !a.file) {
    const loc = await resolveSymbol(a.symbol);
    uri = loc.uri; start = loc.range.start; end = loc.range.end;
  } else {
    uri = await resolveUri(a.file);
  }
  const doc = await vscode.workspace.openTextDocument(uri);
  const visible = vscode.window.visibleTextEditors.find((e) => e.document === doc);
  const ed = await vscode.window.showTextDocument(doc, { viewColumn: visible ? visible.viewColumn : vscode.ViewColumn.Active, preserveFocus: true, preview: false });
  const last = doc.lineCount - 1;
  if (!start) {
    const l1 = Math.max(0, Math.min(last, (a.line || 1) - 1));
    const l2 = Math.max(l1, Math.min(last, (a.end_line || a.line || 1) - 1));
    start = new vscode.Position(l1, a.col ? a.col - 1 : 0);
    end = new vscode.Position(l2, a.end_col ? a.end_col - 1 : doc.lineAt(l2).text.length);
  }
  const range = new vscode.Range(start, end);
  ed.revealRange(range, range.end.line - range.start.line > 25 ? vscode.TextEditorRevealType.AtTop : vscode.TextEditorRevealType.InCenter);
  if (a.select) ed.selection = new vscode.Selection(range.start, range.end);
  else ed.selection = new vscode.Selection(range.start, range.start);
  if (a.clear) clearHighlight(a.clear);
  if (a.highlight) {
    const id = a.id || `h-${Date.now()}`;
    clearHighlight(id);
    const type = vscode.window.createTextEditorDecorationType({ ...KIND_STYLE[a.kind] || KIND_STYLE.focus, isWholeLine: !a.col,
      overviewRulerLane: vscode.OverviewRulerLane.Center });
    const opts = { range };
    if (a.message) {
      opts.hoverMessage = new vscode.MarkdownString(a.message);
      const note = a.message.length > 140 ? a.message.slice(0, 139) + '…' : a.message;
      ed.setDecorations(type, [opts, { range: new vscode.Range(range.start.line, 0, range.start.line, 0),
        renderOptions: { after: { contentText: `  ◀ ${note}`, color: new vscode.ThemeColor('editorCodeLens.foreground'), fontStyle: 'italic' } } }]);
    } else {
      ed.setDecorations(type, [opts]);
    }
    const timer = a.duration_s ? setTimeout(() => clearHighlight(id), a.duration_s * 1000) : null;
    highlights.set(id, { type, timer });
  }
  // let the editor paint before the agent starts speaking
  await new Promise((r) => setTimeout(r, 120));
  return { file: S.root && doc.uri.fsPath.startsWith(S.root) ? rel(doc.uri) : doc.uri.fsPath, line: range.start.line + 1, end_line: range.end.line + 1 };
}

function editorState() {
  const ed = vscode.window.activeTextEditor || vscode.window.visibleTextEditors[0];
  const folders = (vscode.workspace.workspaceFolders || []).map((f) => f.uri.fsPath);
  const open = vscode.window.visibleTextEditors.map((e) => e.document.uri.fsPath);
  if (!ed) return { file: null, workspace_folders: folders, open_files: open };
  const doc = ed.document, sel = ed.selection, vis = ed.visibleRanges[0];
  return {
    file: S.root && doc.uri.fsPath.startsWith(S.root) ? rel(doc.uri) : doc.uri.fsPath, abs_path: doc.uri.fsPath,
    language: doc.languageId, line: sel.active.line + 1, col: sel.active.character + 1,
    selection: sel.isEmpty ? null : { line: sel.start.line + 1, col: sel.start.character + 1, end_line: sel.end.line + 1,
      end_col: sel.end.character + 1, text: doc.getText(sel).slice(0, 4000) },
    visible: vis ? [vis.start.line + 1, vis.end.line + 1] : null, dirty: doc.isDirty,
    workspace_folders: folders, open_files: open,
  };
}

async function runCommand(d) {
  let result, error;
  try {
    if (d.command === 'editor.show') result = await editorShow(d.args || {});
    else if (d.command === 'editor.state') result = editorState();
    else if (d.command === 'editor.clear') result = { cleared: clearHighlight(d.args && d.args.id) };
    else throw new Error(`unknown command ${d.command}`);
  } catch (e) { error = e.message; }
  log(`command ${d.command}: ${error || 'ok'}`);
  S.client.post(`/api/frontends/${S.fe}/result`, error ? { id: d.id, ok: false, error } : { id: d.id, ok: true, result }).catch(() => {});
}

// ---------------------------------------------------------------------------------------------- visualizer
function viewerPath(hint) {
  const set = cfg().get('viewerPath');
  for (const p of [set, hint]) if (p && fs.existsSync(path.join(p, 'index.html'))) return p;
  return null;
}

async function pickVisualization() {
  const r = await S.client.post('/api/tools/viz_list', { arguments: {} });
  const list = (r && r.result) || [];
  const p = await vscode.window.showQuickPick(list.map((x) => ({ label: x.id, description: x.title || '', detail: `${x.kind || ''} · ${x.steps || 0} steps` })));
  if (p) await openVisualization(p.label);
}

function vizHtml(webview, root) {
  const u = (p) => webview.asWebviewUri(vscode.Uri.file(path.join(root, p))).toString();
  const src = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
  const scripts = [...src.matchAll(/<script src="([^"]+)"/g)].map((m) => m[1].split('?')[0]);
  if (fs.existsSync(path.join(root, 'scenarios.bundle.js')) && !scripts.includes('scenarios.bundle.js')) {
    const i = scripts.findIndex((s) => s.endsWith('app.js'));
    scripts.splice(i < 0 ? scripts.length : i, 0, 'scenarios.bundle.js');
  }
  const styles = [...src.matchAll(/<link rel="stylesheet" href="([^"]+)"/g)].map((m) => m[1].split('?')[0]);
  const csp = webview.cspSource;
  return `<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src ${csp}; style-src ${csp}; img-src ${csp} data: blob:; media-src ${csp} blob:; font-src ${csp}; connect-src ${csp};">
${styles.map((s) => `<link rel="stylesheet" href="${u(s)}">`).join('')}
</head><body><div id="execviz-app" data-messages="1" data-keyboard="focus" data-hash="0" data-theme="dark"></div>
${scripts.map((s) => `<script src="${u(s)}"></script>`).join('\n')}</body></html>`;
}

async function openVisualization(id, hint, step) {
  const root = viewerPath(hint);
  if (!root) { vscode.window.showWarningMessage('nspace: set nspace.viewerPath to the exec-visualizer viewer folder'); return; }
  let scenario = null;
  try { scenario = JSON.parse(fs.readFileSync(path.join(root, 'scenarios', `${id}.json`), 'utf8')); } catch (e) { /* the player loads it by id */ }
  if (!S.viz) {
    S.viz = vscode.window.createWebviewPanel('nspace.viz', `viz: ${id}`, vscode.ViewColumn.Beside,
      { enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [vscode.Uri.file(root)] });
    S.vizReady = false;
    S.viz.onDidDispose(() => { S.viz = null; });
    S.viz.webview.onDidReceiveMessage((m) => {
      if (m && m.type === 'execviz.ready') { S.vizReady = true; if (S.vizPending) S.viz.webview.postMessage(S.vizPending); }
      if (m && m.type === 'execviz.code' && m.focus) revealCode(m).catch(() => {});
    });
    S.viz.webview.html = vizHtml(S.viz.webview, root);
  }
  S.viz.title = `viz: ${id}`;
  S.viz.reveal(vscode.ViewColumn.Beside, true);
  S.vizPending = scenario ? { type: 'execviz.load', scenario } : { type: 'execviz.load', id };
  if (S.vizReady) S.viz.webview.postMessage(S.vizPending);
  if (step) setTimeout(() => S.viz && S.viz.webview.postMessage({ type: 'execviz.seek', step }), 800);
}

async function revealCode(m) {
  if (!S.root) return;
  const found = await vscode.workspace.findFiles(`**/${m.focus.file}`, '**/node_modules/**', 1);
  if (!found.length) return;
  const doc = await vscode.workspace.openTextDocument(found[0]);
  const ed = await vscode.window.showTextDocument(doc, { viewColumn: vscode.ViewColumn.One, preserveFocus: true, preview: true });
  const line = Math.max(0, Math.min(doc.lineCount - 1, (m.focus.line || 1) - 1));
  ed.revealRange(new vscode.Range(line, 0, line, 0), vscode.TextEditorRevealType.InCenterIfOutsideViewport);
  ed.selection = new vscode.Selection(line, 0, line, 0);
}

module.exports = { activate, deactivate };
