// nspace web frontend: no framework, no build. Registers itself, listens to /api/events (SSE), re-renders the open
// view when an event touches it. Any other frontend can do the same with the HTTP API.
'use strict';
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const ago = (t) => { if (!t) return ''; const d = Date.now() / 1000 - t; return d < 60 ? `${d | 0}с` : d < 3600 ? `${d / 60 | 0}м` : d < 86400 ? `${d / 3600 | 0}ч` : `${d / 86400 | 0}д`; };
const token = new URLSearchParams(location.search).get('token') || localStorage.getItem('nspace-token') || '';
const hdr = token ? { Authorization: `Bearer ${token}` } : {};
async function api(path, body, method) {
  const r = await fetch(path, { method: method || (body ? 'POST' : 'GET'), headers: { 'Content-Type': 'application/json', ...hdr }, body: body ? JSON.stringify(body) : undefined });
  const j = r.headers.get('content-type')?.includes('json') ? await r.json() : await r.text();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

const views = {
  sessions: { title: 'Сессии', topics: ['agent.*'], async render(el) {
    const rows = await api('/api/agent/sessions?limit=100');
    el.innerHTML = `<p><button class="act" id="new">Новая сессия Claude</button></p>
      <table><tr><th>Сессия</th><th>Папка</th><th>Статус</th><th></th><th></th></tr>${rows.map((s) => `
      <tr><td>${esc(s.name || '(без имени)')}<div class="mut">${esc(s.id)}</div></td><td class="mut">${esc(s.cwd)}</td>
      <td>${esc(s.status)} <span class="mut">${ago(s.last_seen)}</span></td>
      <td><button class="act" data-send="${esc(s.id)}">Написать</button></td>
      <td><button class="act" data-inbox="${esc(s.id)}">Входящие</button></td></tr>`).join('')}</table><div id="detail"></div>`;
    $('#new', el).onclick = async () => {
      const prompt = window.prompt('Промпт для новой сессии', '');
      if (prompt === null) return;
      const r = await api('/api/agent/new', { prompt, frontend: state.id });
      location.href = r.url;
    };
    el.querySelectorAll('[data-send]').forEach((b) => b.onclick = async () => {
      const text = window.prompt('Сообщение сессии'); if (!text) return;
      await api(`/api/agent/sessions/${b.dataset.send}/send`, { text, source: state.id });
    });
    el.querySelectorAll('[data-inbox]').forEach((b) => b.onclick = async () => {
      const msgs = await api(`/api/agent/sessions/${b.dataset.inbox}/inbox`);
      $('#detail', el).innerHTML = msgs.map((m) => `<div class="thread"><span class="mut">#${m.id} ${esc(m.kind)} · ${esc(m.status)}${m.delivered_via ? ' via ' + esc(m.delivered_via) : ''}</span><pre>${esc(m.text)}</pre></div>`).join('') || '<p class="mut">пусто</p>';
    });
  } },
  tickets: { title: 'Тикеты', topics: ['entity.tickets.*', 'entity.prs.*', 'entity.ticket_sessions.*'], async render(el) {
    const rows = await api('/api/entities/tickets?limit=300&props=1');
    el.innerHTML = rows.length ? `<table><tr><th>Тикет</th><th>Статус</th><th>На ком</th><th>Свойства</th></tr>${rows.map((t) => `
      <tr><td><a href="${esc(t.url || '#')}" target="_blank">${esc(t.key)}</a> ${esc(t.title)}</td><td>${esc(t.status)}</td><td>${esc(t.assignee)}</td>
      <td class="mut">${esc(Object.entries(t.props || {}).map(([k, v]) => `${k}=${JSON.stringify(v)}`).join(' '))}</td></tr>`).join('')}</table>`
      : '<p class="mut">Тикетов пока нет: их приносят плагины сбора данных или сессии с ключом тикета в имени.</p>';
  } },
  threads: { title: 'Треды', topics: ['thread.*', 'batch.*'], async render(el) {
    const rows = await api('/api/threads?limit=100');
    const full = await Promise.all(rows.slice(0, 30).map((t) => api(`/api/threads/${t.id}`)));
    el.innerHTML = full.map((t) => `<div class="thread"><b>${esc(t.anchor?.file || '')}${t.anchor?.start ? ':' + (t.anchor.start.line + 1) : ''}</b>
      <span class="mut">${esc(t.status)} · ${esc(t.session_id || '')}</span>
      ${t.anchor?.snippet ? `<pre>${esc(t.anchor.snippet)}</pre>` : ''}
      ${t.messages.map((m) => `<div class="msg-${esc(m.role)}"><b>${m.role === 'agent' ? 'агент' : 'я'}:</b> ${esc(m.text)}</div>`).join('')}</div>`).join('')
      || '<p class="mut">Тредов нет. Их создаёт плагин VS Code (комментарии к коду).</p>';
  } },
  jobs: { title: 'Задачи', topics: ['job.*', 'schedule.*'], async render(el) {
    const [jobs, sch] = await Promise.all([api('/api/jobs?limit=50'), api('/api/schedules')]);
    el.innerHTML = `<h3>Расписания</h3><table><tr><th>Имя</th><th>Когда</th><th>Последний запуск</th><th>Следующий</th><th></th></tr>${sch.map((s) => `
      <tr><td>${esc(s.name)}</td><td class="mut">${esc(s.spec)}</td><td class="${s.last_status === 'error' ? 'bad' : ''}">${esc(s.last_status || '')} ${ago(s.last_run)}
      ${s.last_error ? `<details><summary>ошибка</summary><pre>${esc(s.last_error)}</pre></details>` : ''}</td>
      <td class="mut">${s.next_run ? new Date(s.next_run * 1000).toLocaleTimeString() : ''}</td><td><button class="act" data-run="${esc(s.name)}">Запустить</button></td></tr>`).join('')}</table>
      <h3>Задачи</h3><table><tr><th>Вид</th><th>Статус</th><th>Этапы</th><th>Когда</th></tr>${jobs.map((j) => `
      <tr><td>${esc(j.kind)}</td><td class="${j.status === 'failed' ? 'bad' : j.status === 'done' ? 'ok' : ''}">${esc(j.status)}</td>
      <td class="mut">${esc((j.progress || []).map((p) => p.stage).join(' → '))}</td><td class="mut">${ago(j.created_at)}</td></tr>`).join('')}</table>`;
    el.querySelectorAll('[data-run]').forEach((b) => b.onclick = () => api(`/api/schedules/${b.dataset.run}/run`, {}));
  } },
  system: { title: 'Система', topics: ['service.*', 'frontend.*'], async render(el) {
    const st = await api('/api/status');
    el.innerHTML = `<p>${esc(st.instance)} · ${esc(st.mode)} · схема v${esc(st.schema_version)} · аптайм ${ago(Date.now() / 1000 - st.uptime)}</p>
      <h3>Плагины</h3><table><tr><th>Плагин</th><th>Тулы</th><th>Расписания</th></tr>${st.plugins.map((p) => `
      <tr><td>${esc(p.name)} ${p.error ? `<span class="bad">${esc(p.error)}</span>` : ''}<div class="mut">${esc(p.description || '')}</div></td>
      <td class="mut">${esc((p.tools || []).join(', '))}</td><td class="mut">${esc((p.schedules || []).join(', '))}</td></tr>`).join('')}</table>
      <h3>Фронтенды</h3><pre>${esc(JSON.stringify(st.frontends, null, 1))}</pre>`;
  } },
};

const state = { view: location.hash.slice(1) || 'sessions', id: null, timer: null };
function nav() {
  $('#nav').innerHTML = Object.entries(views).map(([k, v]) => `<button data-v="${k}" class="${k === state.view ? 'on' : ''}">${v.title}</button>`).join('');
  $('#nav').querySelectorAll('button').forEach((b) => b.onclick = () => { location.hash = b.dataset.v; });
}
async function render() {
  nav();
  try { await views[state.view].render($('#view')); } catch (e) { $('#view').innerHTML = `<p class="bad">${esc(e.message)}</p>`; }
}
function touches(topic) {
  return views[state.view].topics.some((p) => p === topic || (p.endsWith('*') && topic.startsWith(p.slice(0, -1))));
}
function onEvent(ev) {
  const li = document.createElement('li');
  li.innerHTML = `<b>${esc(ev.topic)}</b> <span class="mut">${new Date(ev.ts * 1000).toLocaleTimeString()} ${esc(ev.source || '')}</span>`;
  $('#events').prepend(li);
  while ($('#events').children.length > 200) $('#events').lastChild.remove();
  if (ev.topic === 'agent.open_url' && ev.data?.url && !ev.data.opened_by_service) li.innerHTML += ` <a href="${esc(ev.data.url)}">открыть</a>`;
  if (touches(ev.topic)) { clearTimeout(state.timer); state.timer = setTimeout(render, 150); }   // coalesce bursts
}
async function connect() {
  const fe = await api('/api/frontends/register', { kind: 'web', name: navigator.userAgent.split(' ').pop(), id: sessionStorage.getItem('nspace-fe'),
    capabilities: ['events', 'open_url'], meta_schema: {} });
  state.id = fe.id; sessionStorage.setItem('nspace-fe', fe.id);
  const es = new EventSource(`/api/events?frontend=${fe.id}${token ? '&token=' + token : ''}`);
  es.onopen = () => $('#conn').classList.add('on');
  es.onerror = () => $('#conn').classList.remove('on');
  es.onmessage = (m) => onEvent(JSON.parse(m.data));
  setInterval(() => api(`/api/frontends/${fe.id}/heartbeat`, {}).catch(() => {}), 60000);
}
window.addEventListener('hashchange', () => { state.view = location.hash.slice(1) || 'sessions'; render(); });
render();
connect().catch((e) => console.error(e));
