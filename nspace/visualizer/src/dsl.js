/*
 * execviz DSL: vocabulary, validation and compilation of a scenario into
 * per-step snapshots. No dependencies; works as a classic browser script
 * (window.ExecViz.dsl) and as a CommonJS module in Node (tests).
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else (root.ExecViz = root.ExecViz || {}).dsl = api;
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const VERSION = 'execviz/1';

  // ---- Closed vocabulary: only types live in the DSL, names live in scenarios.
  const ACTOR_TYPES = {
    node: 'process / host / server instance',
    client: 'external caller: user, application, driver',
    service: 'cluster-wide service or replicated group seen as one actor',
    component: 'logical subsystem inside a node (manager, handler, scheduler, monitor)',
    thread: 'thread, thread pool, worker',
    timer: 'scheduled task / periodic tick',
    clock: 'wall, monotonic or logical clock',
    harness: 'test, operator, tool driving the system'
  };
  const OBJECT_TYPES = {
    transaction: 'unit of work with a lifecycle',
    lock: 'lock or lock queue on a resource',
    record: 'row / key / version / uncommitted write',
    replica: 'copy of a replicated group (shard, partition) on a node',
    log: 'log entry / index of a replicated log',
    snapshot: 'snapshot or checkpoint',
    future: 'future / promise / pending callback',
    state: 'in-memory or persisted metadata, context, cache',
    config: 'configuration / membership / ownership, incl. time-limited grants such as leases',
    storage: 'storage engine, data store, file',
    counter: 'quota, limit, resource counter, sequence number',
    value: 'plain value, timestamp, result',
    error: 'error / status returned to someone'
  };
  const RELATION_TYPES = {
    holds: 'owns a lock / resource',
    waits: 'waits for a lock / future / actor',
    depends: 'depends on another entity',
    replicates: 'replication / follow link',
    member: 'member of a group / configuration',
    subscribes: 'subscription / watch',
    refers: 'generic reference'
  };
  const ACTOR_STATES = ['up', 'busy', 'blocked', 'paused', 'partitioned', 'restarting', 'down', 'stopped'];
  // colours: neutral (blue-grey), ok (cyan: healthy, holding), good (green: done, committed), progress (yellow: under way),
  // warn (orange: waiting, suspicious), bad (red: failed, lost)
  const TONES = ['neutral', 'ok', 'good', 'progress', 'warn', 'bad'];
  // what a scenario shows: a bug (ends in a violation) or a normal run (ends in a success)
  // proof: a correct design shown as its execution graph, with happens-before claims the compiler checks
  const KINDS = ['bug', 'normal', 'proof'];
  const CLAIM_FIELDS = ['id', 'text', 'before', 'concurrent', 'expect'];

  // Ops: required / optional fields. Every reference field is checked.
  const OPS = {
    create:    { req: ['id', 'type', 'at'], opt: ['name', 'state', 'attrs', 'volatile', 'tone'], refs: ['at'] },
    set:       { req: ['id'], opt: ['state', 'attrs', 'name', 'tone'], refs: ['id'] },
    move:      { req: ['id', 'to'], opt: ['state', 'tone'], refs: ['id', 'to'] },
    destroy:   { req: ['id'], opt: ['text', 'lost'], refs: ['id'] },
    send:      { req: ['from', 'to'], opt: ['id', 'label', 'kind', 'arrive'], refs: ['from', 'to'] },
    // an exchange of information (a call, a read of remote state): a request and its response, which may come in the
    // same step (then it flies after the request) or later; from / to of a response default to its request's reversed
    request:   { req: ['id', 'from', 'to'], opt: ['label', 'arrive'], refs: ['from', 'to'] },
    response:  { req: ['re'], opt: ['id', 'from', 'to', 'label', 'arrive'], refs: ['from', 'to'] },
    deliver:   { req: ['id'], opt: [], refs: [] },
    drop:      { req: ['id'], opt: ['text'], refs: [] },
    link:      { req: ['type', 'from', 'to'], opt: ['id', 'label'], refs: ['from', 'to'] },
    unlink:    { req: [], opt: ['id', 'type', 'from', 'to'], refs: [] },
    acquire:   { req: ['by', 'lock'], opt: ['mode'], refs: ['by', 'lock'] },
    release:   { req: ['by', 'lock'], opt: [], refs: ['by', 'lock'] },
    wait:      { req: ['by', 'on'], opt: ['label'], refs: ['by', 'on'] },
    wake:      { req: ['by', 'on'], opt: [], refs: ['by', 'on'] },
    complete:  { req: ['id'], opt: ['state', 'text'], refs: ['id'] },
    fail:      { req: ['id'], opt: ['state', 'text'], refs: ['id'] },
    timeout:   { req: ['id'], opt: ['state', 'text'], refs: ['id'] },
    crash:     { req: ['id'], opt: ['text'], refs: ['id'] },
    stop:      { req: ['id'], opt: ['text'], refs: ['id'] },
    restart:   { req: ['id'], opt: ['text'], refs: ['id'] },
    pause:     { req: ['id'], opt: ['text'], refs: ['id'] },
    resume:    { req: ['id'], opt: [], refs: ['id'] },
    wipe:      { req: ['id'], opt: ['keep', 'text'], refs: ['id'] },
    partition: { req: ['id'], opt: ['text'], refs: ['id'] },
    heal:      { req: ['id'], opt: [], refs: ['id'] },
    clock:     { req: ['id', 'jump'], opt: ['text'], refs: ['id'] },
    note:      { req: ['text'], opt: ['at'], refs: ['at'] },
    violation: { req: ['text'], opt: ['at'], refs: [] },
    success:   { req: ['text'], opt: ['at'], refs: [] }
  };

  // every op that happens somewhere is an event of the execution graph: "ev" names it (for claims and "after"),
  // "after" adds a happens-before edge from named earlier events (a future's continuation, a callback, a barrier)
  // "by" on an op that changes an entity names the actor doing it (its lane), when that is not where the entity lives
  for (const [k, spec] of Object.entries(OPS)) if (!['note', 'violation', 'success'].includes(k)) spec.opt.push('ev', 'after');
  for (const k of ['create', 'set', 'move', 'destroy', 'link', 'unlink', 'complete', 'fail', 'timeout']) OPS[k].opt.push('by');

  // Allowed fields of every structure: anything else is an error, so an author cannot invent entities or fields.
  const FIELDS = {
    scenario: ['dsl', 'id', 'kind', 'title', 'summary', 'initial', 'intro', 'pronounce', 'invariants', 'claims', 'actors', 'objects', 'links', 'steps', 'source', 'baseline', 'alternatives', 'narration', 'runs'],
    baseline: ['name', 'kind', 'title', 'claims'],
    alternative: ['id', 'name', 'kind', 'title', 'claims', 'actors', 'objects', 'links', 'without'],
    source: ['mode', 'root', 'patch', 'repo', 'base', 'head', 'commit', 'pr', 'remote', 'into', 'github', 'dir', 'files', 'title'],
    actor: ['id', 'type', 'name', 'in', 'state', 'attrs'],
    object: ['id', 'type', 'name', 'at', 'state', 'attrs', 'volatile', 'tone'],
    link: ['id', 'type', 'from', 'to', 'label'],
    invariant: ['id', 'text'],
    step: ['at', 'text', 'ops', 'result', 'code', 'transition', 'select']
  };

  const TONE_RULES = [
    ['bad', /abort|fail|lost|error|expired|stale|orphan|leak|wiped|crash|down|hang|denied|overload|timed.?out|violat|reject|killed|destroy|missing|empty|dead|never/i],
    ['warn', /waiting|forever|blocked|slow|paused|throttl|restart|lagging|abandoned|busy|behind|retry|unknown|suspect/i],
    ['progress', /pending|finishing|queued|in.?flight|prepar|starting|applying|replicating|syncing|sending|electing|catching.?up|uncommit|tentative|proposed|voting|started|incomplete|undeliver/i],
    ['good', /commit|applied|done|success|succeeded|complete|finished|\backed|acknowledg|delivered|persisted|durable|healthy|\bok\b/i],
    ['ok', /granted|held|leader|primary|up|ok|active|stable|final|ready|valid|running|fresh/i]
  ];

  function toneOf(state, explicit) {
    if (explicit && TONES.includes(explicit)) return explicit;
    if (state == null || state === '') return 'neutral';
    for (const [tone, re] of TONE_RULES) if (re.test(String(state))) return tone;
    return 'neutral';
  }

  const isActorType = (t) => Object.prototype.hasOwnProperty.call(ACTOR_TYPES, t);
  const isObjectType = (t) => Object.prototype.hasOwnProperty.call(OBJECT_TYPES, t) || t === 'message';
  const clone = (o) => JSON.parse(JSON.stringify(o));

  // Expand ops into a list of ids they touch (for highlighting).
  function touched(op) {
    const ids = [];
    for (const k of ['id', 'at', 'to', 'from', 'by', 'on', 'lock']) {
      const v = op[k];
      if (typeof v === 'string') ids.push(v);
    }
    if ((op.op === 'violation' || op.op === 'success') && Array.isArray(op.at)) ids.push(...op.at);
    return ids;
  }

  // ---- Intro: before step 1 every top-level actor is shown with a ring and one short phrase about it.
  // Deterministic, no LLM: scenario.intro[id] if given; else the part of `initial` that starts with the actor
  // ("A — primary of the data"); else a phrase built from the actor's type and what is on it at the start.
  const INTRO_WORD = { node: 'Нода', client: 'Клиент', service: 'Сервис', component: 'Компонент', thread: 'Поток', timer: 'Таймер', clock: 'Часы', harness: 'Тест' };
  function introOf(sc) {
    const actors = (sc.actors || []).filter((a) => a && !a.in);
    const parts = String(sc.initial || '').split(/;|\.(?:\s|$)/).map((x) => x.trim()).filter(Boolean);
    const out = [];
    for (const a of actors) {
      const word = INTRO_WORD[a.type] || 'Актор';
      let text = sc.intro && Object.prototype.hasOwnProperty.call(sc.intro, a.id) ? sc.intro[a.id].trim() : null;
      if (text === '') continue;
      if (text == null) {
        const esc = a.id.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        const hit = parts.find((p) => new RegExp('^' + esc + '\\s*[—–:-]\\s*\\S').test(p));
        if (hit) text = `${word} ${a.id} — ${hit.replace(new RegExp('^' + esc + '\\s*[—–:-]\\s*'), '')}.`;
      }
      if (text == null) {
        const inside = (sc.objects || []).filter((o) => o && o.at === a.id).map((o) => (o.name || o.id) + (o.state ? ` — ${o.state}` : ''));
        const subs = (sc.actors || []).filter((c) => c && c.in === a.id).map((c) => c.name || c.id);
        const name = a.name && a.name !== a.id ? `: ${a.name}` : '';
        const here = [...subs, ...inside];
        text = `${word} ${a.id}${name}.` + (here.length ? ` Здесь ${here.join(', ')}.` : '');
      }
      out.push({ id: a.id, text: /[.!?…]$/.test(text) ? text : text + '.' });
    }
    return out;
  }

  /**
   * Validate and compile. Returns {errors, warnings, model}.
   * model = { meta, decl: {id: declaration}, order: [ids], steps: [...], snaps: [...] }
   */
  function compile(sc, opts) {
    if (sc && typeof sc === 'object' && (sc.kind === 'diff' || ['alternatives', 'baseline', 'narration', 'runs'].some((k) => sc[k] !== undefined))) return compileAlt(sc, opts);
    const errors = [];
    const warnings = [];
    const err = (where, msg) => errors.push(where + ': ' + msg);

    if (!sc || typeof sc !== 'object') return { errors: ['scenario: not an object'], warnings, model: null };
    if (sc.dsl !== VERSION) err('scenario', `"dsl" must be "${VERSION}"`);
    if (typeof sc.title !== 'string' || !sc.title) err('scenario', '"title" is required');
    if (!KINDS.includes(sc.kind)) err('scenario', `"kind" is required: ${KINDS.concat('diff').map((k) => '"' + k + '"').join(' or ')} (a bug must show a violation, a normal run a success, a proof its happens-before claims, a diff two runs: now and after a change)`);
    if (sc.source !== undefined && (!sc.source || typeof sc.source !== 'object' || Array.isArray(sc.source) || Object.keys(sc.source).some((k) => k !== 'root') || typeof sc.source.root !== 'string')) err('scenario', '"source" of a scenario that is not a diff is {"root": the folder its "code" references are in}; a diff gives its change')
    if (!Array.isArray(sc.actors) || sc.actors.length === 0) err('scenario', '"actors" must be a non-empty array');
    if (!Array.isArray(sc.steps) || sc.steps.length === 0) err('scenario', '"steps" must be a non-empty array');
    const onlyKeys = (o, allowed, where) => { if (o && typeof o === 'object') for (const k of Object.keys(o)) if (!allowed.includes(k)) err(where, `unknown field "${k}" (allowed: ${allowed.join(', ')})`); };
    onlyKeys(sc, FIELDS.scenario, 'scenario');
    if (!Array.isArray(sc.actors) || !Array.isArray(sc.steps)) return { errors, warnings, model: null };
    sc.actors.forEach((a, i) => onlyKeys(a, FIELDS.actor, `actors[${i}]`));
    (sc.objects || []).forEach((o, i) => onlyKeys(o, FIELDS.object, `objects[${i}]`));
    (sc.links || []).forEach((l, i) => onlyKeys(l, FIELDS.link, `links[${i}]`));
    (sc.invariants || []).forEach((v, i) => onlyKeys(v, FIELDS.invariant, `invariants[${i}]`));
    sc.steps.forEach((st, i) => onlyKeys(st, FIELDS.step, `steps[${i}]`));
    if (sc.claims !== undefined && !Array.isArray(sc.claims)) err('scenario', '"claims" must be an array');
    (Array.isArray(sc.claims) ? sc.claims : []).forEach((c, i) => onlyKeys(c, CLAIM_FIELDS, `claims[${i}]`));
    if (errors.length) return { errors, warnings, model: null };

    const decl = {};      // every entity ever declared (first declaration wins for type)
    const order = [];
    const snap0 = { ents: {}, links: {}, msgs: {}, violations: [], successes: [], notes: [] };

    function declare(e, where) {
      if (!e.id || typeof e.id !== 'string') { err(where, 'entity without "id"'); return false; }
      if (decl[e.id] && decl[e.id].type !== e.type) { err(where, `id "${e.id}" re-declared with another type`); return false; }
      if (!decl[e.id]) { decl[e.id] = { id: e.id, type: e.type, kind: isActorType(e.type) ? 'actor' : 'object', name: e.name || e.id, homes: [] }; order.push(e.id); }
      return true;
    }
    const addHome = (id, home) => { const d = decl[id]; if (d && home && !d.homes.includes(home)) d.homes.push(home); };

    // Actors
    sc.actors.forEach((a, i) => {
      const w = `actors[${i}]`;
      if (!isActorType(a.type)) { err(w, `unknown actor type "${a.type}" (allowed: ${Object.keys(ACTOR_TYPES).join(', ')})`); return; }
      if (snap0.ents[a.id]) { err(w, `duplicate id "${a.id}"`); return; }
      if (!declare(a, w)) return;
      const st = a.state || 'up';
      if (!ACTOR_STATES.includes(st)) err(w, `actor state "${st}" not in ${ACTOR_STATES.join('|')}`);
      snap0.ents[a.id] = { alive: true, state: st, at: a.in || null, attrs: clone(a.attrs || {}), name: a.name || a.id, tone: toneOf(st), violated: false, succeeded: false, volatile: false, mark: null };
      addHome(a.id, a.in || null);
    });
    sc.actors.forEach((a, i) => {
      if (a.in) {
        if (!snap0.ents[a.in] || decl[a.in].kind !== 'actor') err(`actors[${i}]`, `"in" refers to unknown actor "${a.in}"`);
        if (a.in === a.id) err(`actors[${i}]`, 'actor inside itself');
      }
    });
    // Objects (initial)
    (sc.objects || []).forEach((o, i) => {
      const w = `objects[${i}]`;
      if (!isObjectType(o.type) || o.type === 'message') { err(w, `unknown object type "${o.type}" (allowed: ${Object.keys(OBJECT_TYPES).join(', ')})`); return; }
      if (snap0.ents[o.id]) { err(w, `duplicate id "${o.id}"`); return; }
      if (!o.at || !snap0.ents[o.at]) { err(w, `"at" must name an existing actor or object, got "${o.at}"`); return; }
      if (!declare(o, w)) return;
      snap0.ents[o.id] = { alive: true, state: o.state || '', at: o.at, attrs: clone(o.attrs || {}), name: o.name || o.id, tone: toneOf(o.state, o.tone), violated: false, succeeded: false, volatile: !!o.volatile, mark: null };
      addHome(o.id, o.at);
    });
    (sc.links || []).forEach((l, i) => {
      const w = `links[${i}]`;
      if (!RELATION_TYPES[l.type]) err(w, `unknown relation type "${l.type}"`);
      else if (!snap0.ents[l.from] || !snap0.ents[l.to]) err(w, `link endpoints must exist ("${l.from}" -> "${l.to}")`);
      else { const id = l.id || `${l.type}:${l.from}>${l.to}`; snap0.links[id] = { type: l.type, from: l.from, to: l.to, label: l.label || '', alive: true }; }
    });
    if (sc.intro !== undefined) {
      if (!sc.intro || typeof sc.intro !== 'object' || Array.isArray(sc.intro)) err('intro', 'must be an object: {"actor id": "what to say about it"}');
      else for (const [k, v] of Object.entries(sc.intro)) {
        if (!(sc.actors || []).some((a) => a && a.id === k)) err('intro', `"${k}" is not an actor id`);
        if (typeof v !== 'string') err('intro', `"${k}": must be a string ("" leaves the actor out)`);
      }
    }
    if (sc.pronounce !== undefined) {
      if (!sc.pronounce || typeof sc.pronounce !== 'object' || Array.isArray(sc.pronounce)) err('pronounce', 'must be an object: {"word": "how to say it"}');
      else for (const [k, v] of Object.entries(sc.pronounce)) if (typeof v !== 'string' || !v.trim() || !k.trim()) err('pronounce', `"${k}": the pronunciation must be a non-empty string`);
        else if (/[а-яё]/i.test(v) && !v.includes('+') && (v.match(/[аеёиоуыэюя]/gi) || []).length > 1)
          warnings.push(`pronounce: "${k}": "${v}" has no stress mark; the Russian stress model will guess it (put + before the stressed vowel, or drop the entry: the English dictionary already stresses it)`);
    }
    const invariantIds = new Set((sc.invariants || []).map((x) => x.id));

    // Steps
    const snaps = [snap0];
    const steps = [];
    let msgSeq = 0;
    const requests = {};   // request id -> {from, to, step, msg, answered, phase, inner}
    let cur = snap0;
    let violationCount = 0, successCount = 0;
    // ---- execution graph (happens-before), derived from the ops: one lane per actor (an actor runs its events in
    // order), an event per op on the lane of the actor it happens in, edges: program order, message send -> receipt,
    // lock release -> next acquire, future completion -> wake, and explicit "after"
    const hb = { lanes: [], events: [], edges: [], names: {} };
    const lastOnLane = {}, lastRelease = {}, completedBy = {}, sentEv = {}, changedBy = {};
    const addEdge = (from, to, type, label) => { if (from != null && to != null && from !== to) hb.edges.push({ from, to, type, label: label || '' }); };

    sc.steps.forEach((step, si) => {
      const w = `steps[${si}]`;
      const next = clone(cur);
      next.notes = [];
      // messages delivered/dropped in the previous step are gone now
      for (const [id, m] of Object.entries(next.msgs)) if (m.status !== 'inflight') delete next.msgs[id];
      // flags that only last one step
      for (const e of Object.values(next.ents)) e.mark = null;
      const events = [];
      const desc = [];
      const touchedIds = new Set();
      const top = (id) => { let o = id, g = 0; while (next.ents[o] && next.ents[o].at && g++ < 50) o = next.ents[o].at; return o; };
      const nm = (id) => {
        const n = (next.ents[id] && next.ents[id].name) || (decl[id] && decl[id].name) || id;
        if (!next.ents[id]) return n;
        const twins = Object.entries(next.ents).some(([o, x]) => o !== id && x.name === n && (x.alive || o === id));
        const t = top(id);
        return twins && t !== id ? `${n} on ${(next.ents[t] && next.ents[t].name) || t}` : n;
      };
      const q = (s) => `«${s}»`;
      const stTxt = (s) => (s ? `, state ${s}` : '');
      const describeOp = (op, prev, evs) => {
        const e = op.id ? next.ents[op.id] : null;
        const out = (s) => desc.push(s);
        switch (op.op) {
          case 'create': out(`${(e && e.name) || op.id} appears in ${nm(op.at)}${stTxt(e && e.state)}`); break;
          case 'set':
            if (prev && e && prev.state !== e.state) out(`${nm(op.id)}: ${prev.state || '—'} → ${e.state || '—'}`);
            else if (op.attrs) out(`${nm(op.id)}: ${Object.entries(op.attrs).map(([k, v]) => k + ' = ' + v).join(', ')}`);
            else if (op.name && prev) out(`${prev.name} is now ${op.name}`);
            break;
          case 'complete': out(`${nm(op.id)} completes${stTxt(e && e.state)}`); break;
          case 'fail': out(`${nm(op.id)} fails${stTxt(e && e.state)}`); break;
          case 'timeout': out(`${nm(op.id)} times out${stTxt(e && e.state)}`); break;
          case 'move': out(`${nm(op.id)} moves from ${nm(prev && prev.at)} to ${nm(op.to)}`); break;
          case 'destroy': out(`${nm(op.id)} ${op.lost ? 'is lost' : 'is removed'}${op.text ? ': ' + op.text : ''}`); break;
          case 'send': out(`${nm(op.from)} sends ${q(op.label || 'message')} to ${nm(op.to)}${op.arrive === false ? ', it stays in flight' : ''}`); break;
          case 'request': out(`${nm(op.from)} asks ${nm(op.to)}: ${q(op.label || op.id)}${op.arrive === false ? ', it stays in flight' : ''}`); break;
          case 'response': out(`${nm(op.from)} answers ${nm(op.to)}: ${q(op.label || 'response')}${op.arrive === false ? ', it stays in flight' : ''}`); break;
          case 'deliver': { const m = next.msgs[op.id]; out(`${q((m && m.label) || op.id)} reaches ${nm(m && m.to)}`); break; }
          case 'drop': { const m = next.msgs[op.id]; out(`${q((m && m.label) || op.id)} is lost on the way to ${nm(m && m.to)}`); break; }
          case 'link': out(`${nm(op.from)} ${op.type} ${nm(op.to)}${op.label ? ' (' + op.label + ')' : ''}`); break;
          case 'unlink': out(`${nm(op.from)} no longer ${op.type} ${nm(op.to)}`); break;
          case 'acquire': out(`${nm(op.by)} takes ${nm(op.lock)}${op.mode ? ' in mode ' + op.mode : ''}`); break;
          case 'release': out(`${nm(op.by)} releases ${nm(op.lock)}`); break;
          case 'wait': out(`${nm(op.by)} starts waiting on ${nm(op.on)}${op.label ? ' (' + op.label + ')' : ''}`); break;
          case 'wake': out(`${nm(op.by)} stops waiting on ${nm(op.on)}`); break;
          case 'crash': out(`${nm(op.id)} crashes`); break;
          case 'stop': out(`${nm(op.id)} stops`); break;
          case 'restart': out(`${nm(op.id)} restarts`); break;
          case 'pause': out(`${nm(op.id)} pauses`); break;
          case 'resume': out(`${nm(op.id)} resumes`); break;
          case 'partition': out(`${nm(op.id)} is cut off from the others`); break;
          case 'heal': out(`${nm(op.id)} is reachable again`); break;
          case 'wipe': out(`everything inside ${nm(op.id)} is wiped${op.keep && op.keep.length ? ' except ' + op.keep.map(nm).join(', ') : ''}`); break;
          case 'clock': out(`${nm(op.id)} jumps ${op.jump}`); break;
          default: break; // note, violation and success have their own boxes
        }
        if (op.op !== 'destroy') {
          const lost = evs.filter((v) => v.kind === 'destroy' && v.how).map((v) => nm(v.id));
          if (lost.length) desc.push(`lost with it: ${lost.join(', ')}`);
          const dropped = evs.filter((v) => v.kind === 'drop' && op.op !== 'drop').map((v) => q((next.msgs[v.id] && next.msgs[v.id].label) || v.id));
          if (dropped.length) desc.push(`messages in flight are lost: ${dropped.join(', ')}`);
        } else {
          const lost = evs.filter((v) => v.kind === 'destroy' && v.how).map((v) => nm(v.id));
          if (lost.length) desc.push(`removed with it: ${lost.join(', ')}`);
        }
      };
      if (typeof step.text !== 'string' || !step.text) err(w, '"text" is required');
      if (!Array.isArray(step.ops)) { err(w, '"ops" must be an array'); steps.push({ at: step.at || '', text: step.text || '', events, desc, touched: [], result: !!step.result }); snaps.push(next); cur = next; return; }

      const live = (id) => next.ents[id] && next.ents[id].alive;
      const need = (ow, id, what) => { if (!live(id)) { err(ow, `${what} "${id}" does not exist (or was destroyed) at this step`); return false; } return true; };
      const kindOf = (id) => decl[id] && decl[id].kind;
      const setState = (id, state, tone) => {
        const e = next.ents[id];
        if (state === undefined) return;
        if (kindOf(id) === 'actor' && !ACTOR_STATES.includes(state)) err(w, `actor state "${state}" not in ${ACTOR_STATES.join('|')}`);
        e.state = state; e.tone = toneOf(state, tone);
      };
      const dropChildren = (actorId, pred, how) => {
        for (const [id, e] of Object.entries(next.ents)) {
          if (!e.alive || kindOf(id) !== 'object') continue;
          // walk ownership chain up to the actor's top
          let owner = e.at; let hit = false; let guard = 0;
          while (owner && guard++ < 50) { if (owner === actorId) { hit = true; break; } owner = next.ents[owner] ? next.ents[owner].at : null; }
          if (hit && pred(id, e)) { e.alive = false; e.lost = true; events.push({ kind: 'destroy', id, lost: true, how }); }
        }
        for (const [lid, l] of Object.entries(next.links)) if (l.alive && (!live(l.from) || !live(l.to))) { l.alive = false; }
      };

      const laneOf = (id) => {
        let cur = id;
        for (let g = 0; cur && g < 50; g++) { if (kindOf(cur) === 'actor') return cur; cur = next.ents[cur] ? next.ents[cur].at : (cur === id && cur ? null : null); }
        return null;
      };
      const newEvent = (lane, text, extra) => {
        if (!lane) return null;
        if (!hb.lanes.includes(lane)) hb.lanes.push(lane);
        const e = { i: hb.events.length, lane, step: si, text, ...extra };
        hb.events.push(e);
        if (lastOnLane[lane] != null) addEdge(lastOnLane[lane], e.i, 'po');
        lastOnLane[lane] = e.i;
        return e.i;
      };
      const hbOp = (op, ow, text) => {
        let main = null;
        const doer = op.by !== undefined && !['acquire', 'release', 'wait', 'wake'].includes(op.op);
        if (doer && (kindOf(op.by) !== 'actor' || !live(op.by))) { err(ow, `"by" must name a live actor, got "${op.by}"`); return; }
        const L0 = (x) => (doer ? op.by : laneOf(x));
        switch (op.op) {
          case 'note': case 'violation': case 'success': return;
          case 'send': case 'request': case 'response': {
            const ev = events.filter((x) => x.kind === 'send').pop();
            main = newEvent(laneOf(op.from), text, { kind: 'send', msg: ev.id });
            if (op.op === 'request') hb.names['req:' + op.id] = main;
            sentEv[ev.id] = main;
            hb.names['send:' + ev.id] = main;
            if (ev.arrive) {
              const r = newEvent(laneOf(op.to), `${q(op.label || (op.op === 'response' ? 'response' : 'message'))} received`, { kind: 'recv', msg: ev.id });
              addEdge(main, r, 'msg', op.label || '');
              hb.names['recv:' + ev.id] = r;
              if (op.op === 'response') hb.names['resp:' + op.re] = r;
            }
            break;
          }
          case 'deliver': {
            const m = next.msgs[op.id];
            main = newEvent(laneOf(m.to), text, { kind: 'recv', msg: op.id });
            addEdge(sentEv[op.id], main, 'msg', m.label || '');
            hb.names['recv:' + op.id] = main;
            break;
          }
          case 'drop': return;
          case 'acquire': {
            main = newEvent(laneOf(op.by), text, { kind: 'acquire' });
            const r = lastRelease[op.lock];
            if (r != null && hb.events[r].lane !== hb.events[main].lane) addEdge(r, main, 'sync', 'release → acquire');
            break;
          }
          case 'release': main = newEvent(laneOf(op.by), text, { kind: 'release' }); lastRelease[op.lock] = main; break;
          case 'wait': main = newEvent(laneOf(op.by), text, { kind: 'wait' }); break;
          case 'wake': {
            main = newEvent(laneOf(op.by), text, { kind: 'wake' });
            // woken by what it waited on: a future's completion, a lock's release, else the last change of that
            // thing by another actor (a slot freed in a full queue, a flag set)
            let c = completedBy[op.on] != null ? completedBy[op.on] : lastRelease[op.on];
            if (c == null && changedBy[op.on] != null && hb.events[changedBy[op.on]].lane !== hb.events[main].lane) c = changedBy[op.on];
            if (c != null) addEdge(c, main, 'sync', 'completes → wakes');
            break;
          }
          case 'complete': case 'fail': case 'timeout':
            main = newEvent(L0(op.id), text, { kind: op.op }); completedBy[op.id] = main; break;
          case 'create': main = newEvent(L0(op.at), text, { kind: 'create' }); break;
          case 'link': case 'unlink': main = newEvent(L0(op.from || (next.links[op.id] && next.links[op.id].from)), text, { kind: op.op }); break;
          default: main = newEvent(L0(op.id), text, { kind: op.op });
        }
        if (main == null) return;
        if (op.id !== undefined && !['send', 'request', 'response', 'deliver'].includes(op.op)) changedBy[op.id] = main;
        if (op.ev !== undefined) {
          if (typeof op.ev !== 'string' || !op.ev) err(ow, '"ev" must be a non-empty string');
          else if (hb.names[op.ev] != null) err(ow, `event name "${op.ev}" is used twice`);
          else { hb.names[op.ev] = main; hb.events[main].name = op.ev; }
        }
        if (op.after !== undefined) {
          for (const a of Array.isArray(op.after) ? op.after : [op.after]) {
            if (hb.names[a] == null) err(ow, `"after": no earlier event named "${a}"`);
            else addEdge(hb.names[a], main, 'after', 'after');
          }
        }
      };

      const uses = [];   // [actor, object]: an actor changes a thing by an op ("by"): it uses it, as a link would say
      const open = [];   // requests of this step not answered yet, in order: a request from their receiver nests in them
      step.ops.forEach((op0, oi) => {
        const ow = `${w}.ops[${oi}]`;
        let op = op0;
        if (op && op.op === 'response' && typeof op.re === 'string' && requests[op.re]) {
          const rq = requests[op.re];
          if ((op.from !== undefined && op.from !== rq.to) || (op.to !== undefined && op.to !== rq.from)) warnings.push(`${ow}: the response to "${op.re}" goes ${op.from || rq.to} → ${op.to || rq.from}, not back from ${rq.to} to ${rq.from}`);
          op = Object.assign({}, op, { from: op.from !== undefined ? op.from : rq.to, to: op.to !== undefined ? op.to : rq.from });
        }
        const spec = OPS[op && op.op];
        if (!spec) { err(ow, `unknown op "${op && op.op}" (allowed: ${Object.keys(OPS).join(', ')})`); return; }
        for (const k of spec.req) if (op[k] === undefined || op[k] === '') err(ow, `"${op.op}" requires "${k}"`);
        for (const k of Object.keys(op)) if (k !== 'op' && !spec.req.includes(k) && !spec.opt.includes(k)) err(ow, `unknown field "${k}" for "${op.op}" (allowed: ${spec.req.concat(spec.opt).join(', ')})`);
        touched(op).forEach((id) => touchedIds.add(id));
        if (typeof op.by === 'string' && typeof op.id === 'string' && op.by !== op.id) uses.push([op.by, op.id]);
        const errBefore = errors.length;
        const prevEnt = op.id && next.ents[op.id] ? { state: next.ents[op.id].state, at: next.ents[op.id].at, name: next.ents[op.id].name } : null;
        const evBefore = events.length;

        switch (op.op) {
          case 'create': {
            if (!isObjectType(op.type) || op.type === 'message') { err(ow, `unknown object type "${op.type}"`); return; }
            if (live(op.id)) { err(ow, `"${op.id}" already exists`); return; }
            if (!need(ow, op.at, 'owner')) return;
            if (!declare(op, ow)) return;
            next.ents[op.id] = { alive: true, state: op.state || '', at: op.at, attrs: clone(op.attrs || {}), name: op.name || (next.ents[op.id] && next.ents[op.id].name) || op.id, tone: toneOf(op.state, op.tone), violated: false, succeeded: false, volatile: !!op.volatile, mark: 'new' };
            addHome(op.id, op.at);
            events.push({ kind: 'create', id: op.id });
            break;
          }
          case 'set': case 'complete': case 'fail': case 'timeout': {
            if (!need(ow, op.id, 'entity')) return;
            const e = next.ents[op.id];
            let st = op.state;
            if (st === undefined && op.op === 'complete') st = kindOf(op.id) === 'actor' ? undefined : 'completed';
            if (st === undefined && op.op === 'fail') st = kindOf(op.id) === 'actor' ? undefined : 'failed';
            if (st !== undefined || op.tone) setState(op.id, st === undefined ? e.state : st, op.tone);
            if (op.name) e.name = op.name;
            if (op.attrs) Object.assign(e.attrs, op.attrs);
            e.mark = op.op === 'set' ? 'changed' : op.op;
            if (op.op !== 'set') events.push({ kind: op.op, id: op.id, text: op.text || '' });
            break;
          }
          case 'move': {
            if (!need(ow, op.id, 'entity') || !need(ow, op.to, 'destination')) return;
            if (kindOf(op.id) !== 'object') { err(ow, 'only objects can move'); return; }
            const e = next.ents[op.id];
            events.push({ kind: 'move', id: op.id, from: e.at, to: op.to });
            e.at = op.to; addHome(op.id, op.to); e.mark = 'moved';
            if (op.state !== undefined) setState(op.id, op.state, op.tone);
            break;
          }
          case 'destroy': {
            if (!need(ow, op.id, 'entity')) return;
            if (kindOf(op.id) !== 'object') { err(ow, 'use stop/crash for actors'); return; }
            next.ents[op.id].alive = false; next.ents[op.id].lost = !!op.lost;
            events.push({ kind: 'destroy', id: op.id, lost: !!op.lost, text: op.text || '' });
            for (const l of Object.values(next.links)) if (l.alive && (l.from === op.id || l.to === op.id)) l.alive = false;
            // children of a destroyed object go with it
            dropChildren(op.id, () => true, 'parent destroyed');
            break;
          }
          case 'send': {
            if (!need(ow, op.from, 'sender') || !need(ow, op.to, 'receiver')) return;
            const id = op.id || `msg${++msgSeq}`;
            if (next.msgs[id]) { err(ow, `message "${id}" already in flight`); return; }
            if (!decl[id]) declare({ id, type: 'message', name: op.label || id }, ow);
            const arrive = op.arrive !== false;
            next.msgs[id] = { from: op.from, to: op.to, label: op.label || '', kind: op.kind || 'request', status: arrive ? 'delivered' : 'inflight', sentAt: si };
            events.push({ kind: 'send', id, from: op.from, to: op.to, label: op.label || '', arrive });
            break;
          }
          case 'request': case 'response': {
            if (op.op === 'response' && !requests[op.re]) { err(ow, `no request "${op.re}" before this response`); return; }
            if (!need(ow, op.from, 'sender') || !need(ow, op.to, 'receiver')) return;
            let id, phase = 0;
            if (op.op === 'request') {
              if (requests[op.id]) { err(ow, `request "${op.id}" is used twice`); return; }
              id = op.id;
              if (next.msgs[id] || (decl[id] && decl[id].type !== 'message')) { err(ow, `request id "${id}" is taken (an entity or a message has it)`); return; }
              // sent while handling a request of this step (from its receiver): after it
              const host = open.slice().reverse().find((r) => r.to === op.from);
              if (host) phase = host.phase + 1;
            } else {
              const rq = requests[op.re];
              if (!rq) { err(ow, `no request "${op.re}" before this response`); return; }
              if (rq.answered) { err(ow, `request "${op.re}" is answered twice`); return; }
              if (rq.step === si && rq.arrive === false) { err(ow, `request "${op.re}" has not arrived: it cannot be answered in the same step`); return; }
              rq.answered = true;
              id = op.id || `${op.re}.response`;
              if (next.msgs[id]) { err(ow, `message "${id}" already in flight`); return; }
              // in the step of its request: after it, and after all that was asked while handling it
              if (rq.step === si) phase = Math.max(rq.phase, rq.inner) + 1;
              const k = open.indexOf(rq);
              if (k >= 0) open.splice(k, 1);
            }
            if (!decl[id]) declare({ id, type: 'message', name: op.label || id }, ow);
            const arrive = op.arrive !== false;
            next.msgs[id] = { from: op.from, to: op.to, label: op.label || '', kind: op.op, rr: op.op, status: arrive ? 'delivered' : 'inflight', sentAt: si };
            events.push({ kind: 'send', id, from: op.from, to: op.to, label: op.label || '', arrive, rr: op.op, re: op.re, phase });
            // what is nested ends no earlier than this
            for (const r of open) if (phase > r.inner) r.inner = phase;
            if (op.op === 'request') {
              const rq = { id, from: op.from, to: op.to, step: si, phase, inner: phase, arrive, answered: false, where: ow };
              requests[id] = rq;
              open.push(rq);
            }
            break;
          }
          case 'deliver': case 'drop': {
            const m = next.msgs[op.id];
            if (!m) { err(ow, `no message "${op.id}" in flight`); return; }
            const sentNow = events.some((ev) => ev.kind === 'send' && ev.id === op.id);
            m.status = op.op === 'deliver' ? 'delivered' : 'dropped';
            events.push({ kind: op.op, id: op.id, sentNow, text: op.text || '' });
            break;
          }
          case 'link': {
            if (!RELATION_TYPES[op.type]) { err(ow, `unknown relation type "${op.type}"`); return; }
            if (!need(ow, op.from, 'link source') || !need(ow, op.to, 'link target')) return;
            const id = op.id || `${op.type}:${op.from}>${op.to}`;
            next.links[id] = { type: op.type, from: op.from, to: op.to, label: op.label || '', alive: true };
            break;
          }
          case 'unlink': {
            const id = op.id || `${op.type}:${op.from}>${op.to}`;
            if (!next.links[id] || !next.links[id].alive) { err(ow, `no link "${id}"`); return; }
            next.links[id].alive = false;
            break;
          }
          case 'acquire': {
            if (!need(ow, op.by, 'holder') || !need(ow, op.lock, 'lock')) return;
            next.links[`holds:${op.by}>${op.lock}`] = { type: 'holds', from: op.by, to: op.lock, label: op.mode || '', alive: true };
            const wl = next.links[`waits:${op.by}>${op.lock}`]; if (wl) wl.alive = false;
            if (decl[op.lock].type === 'lock') setState(op.lock, 'held' + (op.mode ? ' ' + op.mode : ''));
            next.ents[op.lock].mark = 'changed';
            break;
          }
          case 'release': {
            if (!need(ow, op.by, 'holder') || !need(ow, op.lock, 'lock')) return;
            const l = next.links[`holds:${op.by}>${op.lock}`];
            if (!l || !l.alive) { err(ow, `"${op.by}" does not hold "${op.lock}"`); return; }
            l.alive = false;
            const still = Object.values(next.links).some((x) => x.alive && x.type === 'holds' && x.to === op.lock);
            if (!still && decl[op.lock].type === 'lock') setState(op.lock, 'free');
            next.ents[op.lock].mark = 'changed';
            break;
          }
          case 'wait': {
            if (!need(ow, op.by, 'waiter') || !need(ow, op.on, 'awaited')) return;
            next.links[`waits:${op.by}>${op.on}`] = { type: 'waits', from: op.by, to: op.on, label: op.label || '', alive: true };
            break;
          }
          case 'wake': {
            const l = next.links[`waits:${op.by}>${op.on}`];
            if (!l || !l.alive) { err(ow, `"${op.by}" is not waiting on "${op.on}"`); return; }
            l.alive = false;
            break;
          }
          case 'crash': case 'stop': case 'restart': case 'pause': case 'resume': case 'partition': case 'heal': {
            if (!need(ow, op.id, 'actor')) return;
            if (kindOf(op.id) !== 'actor') { err(ow, `"${op.op}" applies to actors only`); return; }
            const map = { crash: 'down', stop: 'stopped', restart: 'up', pause: 'paused', resume: 'up', partition: 'partitioned', heal: 'up' };
            setState(op.id, map[op.op]);
            next.ents[op.id].mark = op.op;
            if (op.op === 'crash' || op.op === 'restart' || op.op === 'stop') dropChildren(op.id, (cid, e) => e.volatile, op.op);
            // messages in flight to a crashed/stopped actor are lost
            if (op.op === 'crash' || op.op === 'stop') for (const [mid, m] of Object.entries(next.msgs)) if (m.status === 'inflight' && m.to === op.id) { m.status = 'dropped'; events.push({ kind: 'drop', id: mid, sentNow: false }); }
            events.push({ kind: op.op, id: op.id, text: op.text || '' });
            break;
          }
          case 'wipe': {
            if (!need(ow, op.id, 'actor or object')) return;
            const keep = new Set(op.keep || []);
            dropChildren(op.id, (cid) => !keep.has(cid), 'wipe');
            events.push({ kind: 'wipe', id: op.id, text: op.text || '' });
            break;
          }
          case 'clock': {
            if (!need(ow, op.id, 'clock')) return;
            next.ents[op.id].attrs.jump = op.jump;
            next.ents[op.id].mark = 'clock';
            events.push({ kind: 'clock', id: op.id, jump: op.jump, text: op.text || '' });
            break;
          }
          case 'note': {
            if (op.at !== undefined && !need(ow, op.at, 'note anchor')) return;
            next.notes.push({ at: op.at || null, text: op.text });
            events.push({ kind: 'note', id: op.at || null, text: op.text });
            break;
          }
          case 'violation': {
            const at = op.at === undefined ? [] : Array.isArray(op.at) ? op.at : [op.at];
            for (const id of at) {
              if (invariantIds.has(id)) continue;
              if (!next.ents[id]) { err(ow, `violation anchor "${id}" is unknown`); continue; }
              next.ents[id].violated = true;
              touchedIds.add(id);
            }
            next.violations.push({ step: si, at, text: op.text });
            violationCount++;
            events.push({ kind: 'violation', at, text: op.text });
            break;
          }
          case 'success': {
            const at = op.at === undefined ? [] : Array.isArray(op.at) ? op.at : [op.at];
            for (const id of at) {
              if (invariantIds.has(id)) continue;
              if (!next.ents[id]) { err(ow, `success anchor "${id}" is unknown`); continue; }
              next.ents[id].succeeded = true;
              touchedIds.add(id);
            }
            next.successes.push({ step: si, at, text: op.text });
            successCount++;
            events.push({ kind: 'success', at, text: op.text });
            break;
          }
        }
        const descBefore = desc.length;
        describeOp(op, prevEnt, events.slice(evBefore));
        if (errors.length === errBefore) hbOp(op, ow, desc.slice(descBefore).join('; '));
      });

      for (const [id, m] of Object.entries(next.msgs)) if (m.status === 'inflight' && (!live(m.from) && !live(m.to))) delete next.msgs[id];
      // messages of a step fly together, an exchange one after the other: phases (a response after its request)
      const phases = 1 + Math.max(0, ...events.filter((e) => e.kind === 'send').map((e) => e.phase || 0));
      // the code of the step, as it is (no sides): refs {file, side: null, from, to}; its transition: the call on its
      // code that leads to the next step {file, line, text?} (no text: the whole line blinks)
      const code = [];
      let transition = null;
      if (step.code !== undefined) {
        if (!Array.isArray(step.code)) err(`steps[${si}]`, '"code" must be an array of code references');
        else step.code.forEach((c) => { const p = parseRef(c, null); if (p.error) err(`steps[${si}]`, p.error); else code.push(p); });
      }
      if (step.transition !== undefined) {
        const tr = step.transition, wt = `steps[${si}].transition`;
        const extra = tr && typeof tr === 'object' ? Object.keys(tr).filter((k) => !['line', 'text', 'file'].includes(k)) : [];
        if (!tr || typeof tr !== 'object' || Array.isArray(tr)) err(wt, 'must be {"line": N, "text"?: "the call", "file"?: "File.java"}');
        else if (extra.length) err(wt, `unknown field "${extra[0]}" (line, text, file)`);
        else if (!Number.isInteger(tr.line) || tr.line < 1) err(wt, '"line" is a line number (1-based)');
        else if (tr.text != null && (typeof tr.text !== 'string' || !tr.text.trim())) err(wt, '"text" is the call to light up, as it is written on that line');
        else if (tr.file == null && !code.length) err(wt, 'give "file", or a "code" reference on this step (its first file is used)');
        else transition = { file: tr.file != null ? tr.file : code[0].file, side: null, line: tr.line, text: tr.text || null };
      }
      // "select": text the editor selects on this step, as a hand would (first character to last): {line, text?, end_line?, file?}
      let select = null;
      if (step.select !== undefined) {
        const x = step.select, ws = `steps[${si}].select`;
        const extra = x && typeof x === 'object' ? Object.keys(x).filter((k) => !['line', 'text', 'end_line', 'file'].includes(k)) : [];
        if (!x || typeof x !== 'object' || Array.isArray(x)) err(ws, 'must be {"line": N, "text"?: "what to select", "end_line"?: M, "file"?: "File.java"}');
        else if (extra.length) err(ws, `unknown field "${extra[0]}" (line, text, end_line, file)`);
        else if (!Number.isInteger(x.line) || x.line < 1) err(ws, '"line" is a line number (1-based)');
        else if (x.file == null && !code.length) err(ws, 'give "file", or a "code" reference on this step');
        else select = { file: x.file != null ? x.file : code[0].file, line: x.line, text: x.text || null, end_line: x.end_line || null };
      }
      steps.push({ at: step.at || '', text: step.text || '', result: !!step.result, events, desc, touched: [...touchedIds], code, transition, select, phases, uses });
      snaps.push(next);
      cur = next;
    });

    for (const rq of Object.values(requests)) if (!rq.answered) warnings.push(`${rq.where}: request "${rq.id}" gets no response by the end (use send for a message that needs none)`);

    // ---- claims: "before": [a, b] holds when a path of happens-before edges leads from a to b;
    // "concurrent": [a, b] holds when neither reaches the other. "expect": "fails" marks a claim a bug breaks.
    const reach = (a, b) => {   // the shortest path of event indices from a to b, or null
      const prev = new Map([[a, null]]), queue = [a];
      const out = {};
      for (const e of hb.edges) (out[e.from] = out[e.from] || []).push(e.to);
      while (queue.length) {
        const x = queue.shift();
        if (x === b) { const path = []; for (let y = b; y != null; y = prev.get(y)) path.unshift(y); return path; }
        for (const y of out[x] || []) if (!prev.has(y)) { prev.set(y, x); queue.push(y); }
      }
      return null;
    };
    const claims = [];
    (Array.isArray(sc.claims) ? sc.claims : []).forEach((c, i) => {
      const w = `claims[${i}]`;
      if (!c || typeof c !== 'object') { err(w, 'must be an object'); return; }
      if (typeof c.text !== 'string' || !c.text) err(w, '"text" is required');
      const pair = c.before || c.concurrent;
      if (!!c.before === !!c.concurrent || !Array.isArray(pair) || pair.length !== 2) { err(w, 'give exactly one of "before": [a, b] or "concurrent": [a, b]'); return; }
      if (c.expect !== undefined && !['holds', 'fails'].includes(c.expect)) err(w, '"expect" is "holds" (default) or "fails"');
      const [a, b] = pair.map((n) => hb.names[n]);
      pair.forEach((n, j) => { if (hb.names[n] == null) err(w, `no event named "${n}" (name one with "ev" on an op, or use send:<msg id> / recv:<msg id>)`); });
      if (a == null || b == null) return;
      const ab = reach(a, b), ba = reach(b, a);
      const holds = c.before ? !!ab : !ab && !ba;
      const expect = c.expect || 'holds';
      const claim = { id: c.id || `C${i + 1}`, text: c.text, type: c.before ? 'before' : 'concurrent', a, b, names: pair, holds, expect, path: c.before ? ab || [] : [] };
      claims.push(claim);
      if ((expect === 'holds') !== holds) {
        const why = c.before ? (ba ? `"${pair[1]}" happens before "${pair[0]}" instead` : `nothing orders "${pair[0]}" before "${pair[1]}": they are concurrent`) : `they are ordered: ${ab ? pair[0] + ' → ' + pair[1] : pair[1] + ' → ' + pair[0]}`;
        err(w, `claim ${claim.id} ${holds ? 'holds' : 'does not hold'} but is expected to ${expect === 'holds' ? 'hold' : 'fail'}: ${why}`);
      }
    });
    hb.claims = claims;

    const kind = sc.kind;
    const last = sc.steps[sc.steps.length - 1];
    if (kind === 'proof') {
      if (!claims.length && !errors.some((e) => e.startsWith('claims'))) err('scenario', 'a proof needs "claims": the happens-before facts that make the design correct');
      if (violationCount > 0) err('scenario', 'a proof has no "violation" op (show a broken run as "kind": "bug")');
      // the claims are the result: shown as successes at the end
      const end = snaps[snaps.length - 1];
      for (const c of claims) end.successes.push({ step: sc.steps.length - 1, at: [], text: `${c.id}: ${c.text}`, claim: c.id });
    } else if (kind === 'bug') {
      if (violationCount === 0) err('scenario', 'no "violation" op: a bug scenario must show where it breaks (for a normal run set "kind": "normal")');
      if (last && !(last.ops || []).some((o) => o.op === 'violation')) warnings.push('scenario: last step has no violation');
    } else {
      if (violationCount > 0) err('scenario', 'a normal scenario has no "violation" op: nothing breaks in it (for a bug set "kind": "bug")');
      if (successCount === 0) err('scenario', 'no "success" op: a normal scenario must show what it achieves');
      if (last && !(last.ops || []).some((o) => o.op === 'success')) warnings.push('scenario: last step has no success');
    }

    const model = {
      meta: { id: sc.id || '', kind: sc.kind, title: sc.title, summary: sc.summary || '', invariants: sc.invariants || [], initial: sc.initial || '', source: sc.source && sc.kind !== 'diff' ? sc.source : null },
      decl, order, steps, snaps, hb, intro: errors.length ? [] : introOf(sc)
    };
    return { errors, warnings, model: errors.length ? null : model };
  }

  // ---- Alternatives: one list of steps that makes several runs of the same scenario. The baseline is what is
  // (the code now, the bug as it is, the base design); up to two named alternatives are what could be (after a PR,
  // a proposed fix, a design variant). A row of "steps" is a step common to all runs, or {"baseline": step,
  // "<alt id>": step | null, ...}: an alternative without its key runs the baseline's step; null leaves the step out
  // of that run; a row without "baseline" runs only in the alternatives that name it. Each run is a full run with its
  // own kind, compiled as an ordinary scenario; what only some runs have is marked (an alternative's own: its colour,
  // the baseline's that an alternative lacks: grey). A change ("kind": "diff") is the same with the code of a PR:
  // its baseline is the code before it, its alternative "after" the code after it; steps point at lines on either
  // side ("code"), checked against the resolved "source".
  const DIFF_KINDS = ['bug', 'normal', 'proof'];
  const BASE = 'baseline';
  const MAX_ALTS = 2;
  const ALT_TAGS = ['added', 'added2'];   // the colour of each alternative's own (1: violet, 2: emerald)
  const ALT_ID = /^[A-Za-z][A-Za-z0-9_-]{0,23}$/;

  /** "File.java:120-140", "File.java@after:120", or {file, side, lines: [a, b] | a} -> {file, side, from, to} */
  function parseRef(c, side) {
    const sideOf = (s) => (s === 'now' || s === BASE ? 'before' : s);
    if (typeof c === 'string') {
      const m = /^([^@:]+)(?:@(before|after|now|baseline))?(?::(\d+)(?:-(\d+))?)?$/.exec(c.trim());
      if (!m) return { error: `"${c}": write "File.java:120-140" or "File.java@after:120-140"` };
      return { file: m[1], side: m[2] ? sideOf(m[2]) : side, from: m[3] ? +m[3] : 0, to: m[4] ? +m[4] : m[3] ? +m[3] : 0 };
    }
    if (!c || typeof c !== 'object' || typeof c.file !== 'string') return { error: 'a code reference is "File.java:120-140" or {"file", "side", "lines": [from, to]}' };
    const extra = Object.keys(c).filter((k) => !['file', 'side', 'lines'].includes(k));
    if (extra.length) return { error: `unknown field "${extra[0]}" in a code reference (file, side, lines)` };
    const s = c.side ? sideOf(c.side) : side;
    if (!['before', 'after'].includes(s)) return { error: `"side" is "before" (the code before the change) or "after" (with the change)` };
    const ln = Array.isArray(c.lines) ? c.lines : c.lines != null ? [c.lines, c.lines] : [0, 0];
    if (ln.length !== 2 || !ln.every((x) => Number.isInteger(x) && x >= 0) || ln[1] < ln[0]) return { error: '"lines" is [from, to] (1-based, from <= to) or one line number' };
    return { file: c.file, side: s, from: ln[0], to: ln[1] };
  }

  function compileAlt(sc, opts) {
    const errors = [], warnings = [];
    const err = (where, msg) => errors.push(where + ': ' + msg);
    const onlyKeys = (o, allowed, where) => { if (o && typeof o === 'object') for (const k of Object.keys(o)) if (!allowed.includes(k)) err(where, `unknown field "${k}" (allowed: ${allowed.join(', ')})`); };
    const isDiff = sc.kind === 'diff';
    onlyKeys(sc, FIELDS.scenario, 'scenario');
    // ---- the runs: the baseline and the alternatives ("runs" is the old form of a diff's)
    let baseSpec = sc.baseline, altSpecs = sc.alternatives;
    if (sc.runs !== undefined) {
      if (!isDiff) err('scenario', '"runs" is the old form of a diff\'s "baseline" / "alternatives"');
      else if (baseSpec !== undefined || altSpecs !== undefined) err('scenario', 'give "baseline" and "alternatives", not "runs" (their old form)');
      else if (!sc.runs || typeof sc.runs !== 'object') err('scenario', '"runs" must be an object');
      else {
        onlyKeys(sc.runs, ['now', 'after'], 'runs');
        warnings.push('scenario: "runs" is the old form: write "baseline": {"kind": ...} and "alternatives": [{"id": "after", "name": ..., "kind": ...}]');
        baseSpec = sc.runs.now;
        altSpecs = sc.runs.after ? [Object.assign({ id: 'after', name: 'after' }, sc.runs.after)] : [];
        if (!baseSpec) err('runs', '"now" is required: {"kind": "bug" | "normal" | "proof"}');
      }
    }
    if (isDiff) {
      if (sc.claims !== undefined) err('scenario', 'a diff keeps "claims" in "baseline" / each alternative');
      for (const k of ['change', 'before']) if (sc[k] !== undefined) err('scenario', `"${k}" is the old diff format: give "source", "baseline", "alternatives" and steps (see DSL.md, Diff)`);
      if (!sc.source || typeof sc.source !== 'object') err('scenario', 'a diff needs "source": {"mode": "commit", "repo", "commit"} (or worktree / staged / commits / branches / patch / files / pr)');
      else onlyKeys(sc.source, FIELDS.source, 'source');
    } else {
      if (!KINDS.includes(sc.kind)) err('scenario', `"kind" is required: ${KINDS.concat('diff').map((k) => '"' + k + '"').join(' or ')}`);
      if (sc.source !== undefined && (!sc.source || typeof sc.source !== 'object' || Array.isArray(sc.source) || Object.keys(sc.source).some((k) => k !== 'root') || typeof sc.source.root !== 'string')) err('scenario', '"source" of a scenario that is not a diff is {"root": the folder its "code" references are in}; a diff gives its change')
    }
    if (baseSpec !== undefined && (!baseSpec || typeof baseSpec !== 'object' || Array.isArray(baseSpec))) { err('baseline', 'must be an object: {"name", "kind"?, "title"?, "claims"?}'); baseSpec = {}; }
    baseSpec = baseSpec || {};
    onlyKeys(baseSpec, FIELDS.baseline, sc.runs ? 'runs.now' : 'baseline');
    let baseKind = sc.kind;
    if (isDiff) {
      baseKind = baseSpec.kind;
      if (!DIFF_KINDS.includes(baseKind)) err(sc.runs ? 'runs.now' : 'baseline', `a diff gives the baseline's kind: "baseline": {"kind": ${DIFF_KINDS.map((k) => '"' + k + '"').join(' | ')}}`);
    } else if (baseSpec.kind !== undefined && baseSpec.kind !== sc.kind) err('baseline', '"kind": the baseline\'s kind is the scenario\'s own "kind"');
    if (!isDiff && baseSpec.claims !== undefined) err('baseline', '"claims": the baseline\'s claims are the scenario\'s own "claims"');
    if (!Array.isArray(altSpecs) || !altSpecs.length) { err('scenario', `"alternatives" is a list of 1 or ${MAX_ALTS}: [{"id": "fix", "name": "Предлагаемый фикс", "kind": "normal"}]` + (isDiff ? ' (a PR: {"id": "after", ...})' : '')); altSpecs = []; }
    if (altSpecs.length > MAX_ALTS) err('alternatives', `at most ${MAX_ALTS} alternatives besides the baseline`);
    const alts = [];
    altSpecs.slice(0, MAX_ALTS).forEach((a, i) => {
      const w = `alternatives[${i}]`;
      if (!a || typeof a !== 'object' || Array.isArray(a)) { err(w, 'must be an object: {"id", "name", "kind"}'); return; }
      onlyKeys(a, FIELDS.alternative, w);
      if (typeof a.id !== 'string' || !ALT_ID.test(a.id)) { err(w, '"id": a short name, letters, digits, _ and - (e.g. "fix", "after")'); return; }
      if (a.id === BASE || a.id === 'now') { err(w, `"id": "${a.id}" is the baseline's`); return; }
      if (alts.some((x) => x.id === a.id)) { err(w, `"id": "${a.id}" is used twice`); return; }
      if (a.name !== undefined && (typeof a.name !== 'string' || !a.name.trim())) err(w, '"name" is a short title shown on the chips');
      const kind = a.kind !== undefined ? a.kind : isDiff ? undefined : baseKind === 'bug' ? 'normal' : baseKind;
      if (!DIFF_KINDS.includes(kind)) err(w, `"kind" is ${DIFF_KINDS.join(' | ')}` + (isDiff ? '' : ' (default: "normal" for a bug\'s alternative, else the scenario\'s kind)'));
      for (const k of ['actors', 'objects', 'links', 'without']) if (a[k] !== undefined && !Array.isArray(a[k])) err(w, `"${k}" must be an array`);
      alts.push({ id: a.id, name: (a.name || a.id).trim(), kind, spec: a, tag: ALT_TAGS[i] });
    });
    if (!Array.isArray(sc.steps) || !sc.steps.length) err('scenario', '"steps" must be a non-empty array');
    if (errors.length) return { errors, warnings, model: null };
    const RUNS = [BASE].concat(alts.map((a) => a.id));
    const runKeys = RUNS.concat('now');

    // ---- rows -> the runs
    const rows = [];
    const lists = {};
    for (const r of RUNS) lists[r] = [];
    let nowAlias = false;
    const parsed = new Map();   // a step object -> its code references, parsed once (several runs may share it)
    const parseStep = (stp, side, w) => {
      const key = side;
      let cache = parsed.get(stp);
      if (!cache) parsed.set(stp, (cache = {}));
      if (cache[key]) return cache[key];
      const first = !Object.keys(cache).length;
      const e = first ? err : () => {};
      const refs = [];
      let trans = null;
      if (stp.code !== undefined) {
        if (!Array.isArray(stp.code)) e(w, '"code" must be an array of code references');
        else stp.code.forEach((c) => { const p = parseRef(c, side); if (p.error) e(w, p.error); else refs.push(p); });
      }
      // "transition": the call on this step's code that leads to the next step: {"line", "text", "file"?}
      if (stp.transition !== undefined) {
        const tr = stp.transition, wt = `${w}.transition`;
        const extra = tr && typeof tr === 'object' ? Object.keys(tr).filter((k) => !['line', 'text', 'file'].includes(k)) : [];
        if (!tr || typeof tr !== 'object' || Array.isArray(tr)) e(wt, 'must be {"line": N, "text": "the call", "file"?: "File.java"}');
        else if (extra.length) e(wt, `unknown field "${extra[0]}" (line, text, file)`);
        else if (!Number.isInteger(tr.line) || tr.line < 1) e(wt, '"line" is a line number (1-based) on the side of this step');
        else if (typeof tr.text !== 'string' || !tr.text.trim()) e(wt, '"text" is the call to light up, as it is written on that line');
        else if (tr.file != null && typeof tr.file !== 'string') e(wt, '"file" is a file name or the end of its path');
        else if (tr.file == null && !refs.length) e(wt, 'give "file", or a "code" reference on this step (its first file is used)');
        else trans = { file: tr.file != null ? tr.file : refs[0].file, side, line: tr.line, text: tr.text };
      }
      return (cache[key] = { refs, trans });
    };
    sc.steps.forEach((row, i) => {
      const w = `steps[${i}]`;
      if (!row || typeof row !== 'object' || Array.isArray(row)) { err(w, 'must be an object'); return; }
      const split = Object.keys(row).some((k) => runKeys.includes(k));
      if (split) {
        onlyKeys(row, runKeys, w);
        if ('now' in row) { if (BASE in row) err(w, '"now" is the old name of "baseline": give one of them'); else nowAlias = true; }
      }
      const base = split ? (BASE in row ? row[BASE] : row.now) : row;
      const v = {};
      for (const r of RUNS) v[r] = r === BASE ? base : split && r in row ? row[r] : base;
      for (const r of RUNS) if (v[r] === undefined) v[r] = null;
      if (RUNS.every((r) => v[r] == null)) { err(w, `the step runs nowhere: give "baseline" or an alternative (${alts.map((a) => '"' + a.id + '"').join(', ')})`); return; }
      const rr = { runs: {}, same: {}, code: {}, trans: {}, kind: 'common' };
      for (const r of RUNS) {
        const stp = v[r];
        rr.runs[r] = -1;
        rr.same[r] = stp != null && stp === v[BASE];
        if (stp == null) continue;
        const wr = split ? `${w}.${r === BASE && !(BASE in row) ? 'now' : r}` : w;
        if (typeof stp !== 'object' || Array.isArray(stp)) { err(wr, 'a step is an object'); continue; }
        // the code of a step: the baseline's (and what an alternative shares with it) is before the change, an
        // alternative's own is after it
        const side = r === BASE || rr.same[r] ? 'before' : 'after';
        const p = parseStep(stp, side, wr);
        rr.runs[r] = lists[r].length;
        rr.code[r] = p.refs.map((c) => Object.assign({}, c));
        rr.trans[r] = p.trans ? Object.assign({}, p.trans) : null;
        const copy = Object.assign({}, stp);
        delete copy.code;
        delete copy.transition;
        lists[r].push(copy);
      }
      if (RUNS.some((r) => !rr.same[r])) rr.kind = 'varied';
      rows.push(rr);
    });
    if (nowAlias) warnings.push('steps: "now" is the old name of "baseline"');
    for (const r of RUNS) if (!lists[r].length) err('steps', `no step runs in "${r}"`);
    if (errors.length) return { errors, warnings, model: null };

    // ---- code references against the resolved source (tools/diffsrc.js), when given
    const src = opts && opts.src;
    if (src && Array.isArray(src.files)) {
      const paths = src.files.map((f) => f.path);
      const byPath = Object.fromEntries(src.files.map((f) => [f.path, f]));
      const count = (f, side) => { const t = side === 'before' ? f.before : f.after; if (!t) return 0; const n = t.split('\n').length; return t.endsWith('\n') ? n - 1 : n; };
      const once = new Set();
      const report = (w, msg) => { if (!once.has(w + msg)) { once.add(w + msg); err(w, msg); } };
      rows.forEach((r, i) => RUNS.forEach((run) => (r.code[run] || []).forEach((c) => {
        const w = `steps[${i}]` + (r.kind === 'common' ? '' : '.' + run);
        const n = c.file.replace(/\\/g, '/');
        const hits = paths.filter((p) => p === n || p.endsWith('/' + n));
        if (hits.length !== 1) { report(w, hits.length ? `"${c.file}" matches ${hits.length} files: give more of the path` : `"${c.file}" is not a changed file of the source (${paths.map((p) => p.split('/').pop()).join(', ')})`); return; }
        c.file = hits[0];
        const lines = count(byPath[hits[0]], c.side);
        if (!lines) report(w, `${c.file.split('/').pop()} has no ${c.side} side (the file is ${byPath[hits[0]].status})`);
        else if (c.to > lines) report(w, `${c.file.split('/').pop()}@${c.side}: lines ${c.from}-${c.to} are past its end (${lines} lines)`);
      })));
      rows.forEach((r, i) => RUNS.forEach((run) => {
        const c = r.trans[run];
        if (!c) return;
        const wt = `steps[${i}]` + (r.kind === 'common' ? '' : '.' + run) + '.transition';
        const n = c.file.replace(/\\/g, '/');
        const hits = paths.filter((p) => p === n || p.endsWith('/' + n));
        if (hits.length !== 1) { report(wt, hits.length ? `"${c.file}" matches ${hits.length} files: give more of the path` : `"${c.file}" is not a file of the source`); return; }
        c.file = hits[0];
        const f = byPath[hits[0]], text = c.side === 'before' ? f.before : f.after;
        const line = text ? text.split('\n')[c.line - 1] : undefined;
        if (line === undefined || c.line > count(f, c.side)) report(wt, `${c.file.split('/').pop()}@${c.side} has no line ${c.line}`);
        else if (!line.includes(c.text)) report(wt, `"${c.text}" is not on ${c.file.split('/').pop()}@${c.side}:${c.line} (the line is: ${line.trim().slice(0, 80)})`);
      }));
    }
    if (errors.length) return { errors, warnings, model: null };

    // ---- each run compiled as an ordinary scenario; an alternative may add actors, objects and links of its own
    // and leave out ("without") some of the baseline's
    const models = {};
    const names = { [BASE]: (baseSpec.name || 'baseline').trim() };
    const kinds = { [BASE]: baseKind };
    for (const a of alts) { names[a.id] = a.name; kinds[a.id] = a.kind; }
    for (const run of RUNS) {
      const a = alts.find((x) => x.id === run);
      const spec = a ? a.spec : baseSpec;
      const one = {};
      for (const k of Object.keys(sc)) if (!['source', 'runs', 'kind', 'steps', 'claims', 'baseline', 'alternatives', 'narration'].includes(k)) one[k] = sc[k];
      one.kind = kinds[run];
      if (spec.title) one.title = (sc.title || '') + ' — ' + spec.title;
      one.steps = lists[run];
      const claims = run === BASE && !isDiff ? sc.claims : spec.claims;
      if (claims) one.claims = claims;
      if (a) {
        const without = new Set(a.spec.without || []);
        for (const id of without) if (![].concat(sc.actors || [], sc.objects || [], sc.links || []).some((x) => x && x.id === id)) err(`alternatives[${alts.indexOf(a)}].without`, `no actor, object or link "${id}" in the scenario`);
        for (const k of ['actors', 'objects', 'links']) one[k] = (sc[k] || []).filter((x) => !(x && without.has(x.id))).concat(a.spec[k] || []);
      }
      const r = compile(one);
      r.errors.forEach((e) => errors.push(run + ': ' + e));
      r.warnings.forEach((w) => warnings.push(run + ': ' + w));
      models[run] = r.model;
    }
    if (errors.length) return { errors, warnings, model: null };
    if (rows.every((r) => r.kind === 'common') && alts.every((a) => !(a.spec.actors || a.spec.objects || a.spec.links || a.spec.without))) warnings.push(`every step is common to all runs: give a step's variant per run ({"baseline": ..., "${alts[0].id}": ...})`);

    // ---- narration: the order in which the story is told (see story())
    const narration = checkNarration(sc.narration, rows, RUNS, err);
    if (errors.length) return { errors, warnings, model: null };

    // ---- one cast for all runs: the union of everything any run declares, so switching runs moves nothing
    const firstAlt = models[alts[0].id], B = models[BASE];
    const decl = {};
    for (const run of RUNS.slice().reverse()) Object.assign(decl, models[run].decl);
    const order = firstAlt.order.slice();
    for (const run of [BASE].concat(RUNS.slice(2))) for (const id of models[run].order) if (!order.includes(id)) order.push(id);
    // what a run does: the entities its steps touch or that are alive in it, its messages (by sender, receiver
    // and label: ids are numbered per run) and its links
    // (all runs declare the whole cast, so "alive" says nothing: an entity takes part in a run when a step of it
    // touches the entity or something inside it, or creates it)
    const seenIn = (m) => {
      const ids = new Set(), msgs = new Set();
      const s0 = m.snaps[0].ents;
      const up = (id, sn) => { for (let k = id, g = 0; k && g < 50; k = sn.ents[k] && sn.ents[k].at, g++) ids.add(k); };
      m.steps.forEach((st, i) => {
        for (const id of st.touched) if (m.decl[id] && m.decl[id].type !== 'message') up(id, m.snaps[i + 1]);
        for (const ev of st.events) if (ev.kind === 'send') { msgs.add(`${ev.from}>${ev.to}:${ev.label}`); up(ev.from, m.snaps[i + 1]); up(ev.to, m.snaps[i + 1]); }
      });
      m.snaps.forEach((sn) => {
        for (const [id, e] of Object.entries(sn.ents)) if (e.alive && !(s0[id] && s0[id].alive) && m.decl[id] && m.decl[id].type !== 'message') up(id, sn);
        for (const [id, l] of Object.entries(sn.links)) if (l.alive) ids.add('link:' + id);
      });
      // an alternative's own declarations (its own actors, objects, links) are its own even when idle
      return { ids, msgs };
    };
    const seen = {};
    for (const run of RUNS) seen[run] = seenIn(models[run]);
    for (const a of alts) for (const k of ['actors', 'objects']) for (const x of a.spec[k] || []) if (x && x.id && models[a.id].snaps[0].ents[x.id]) seen[a.id].ids.add(x.id);
    for (const a of alts) for (const x of a.spec.links || []) if (x && x.id) seen[a.id].ids.add('link:' + x.id);
    const altRuns = alts.map((a) => a.id);
    const tagOf = (run) => (run === BASE ? 'removed' : alts.find((a) => a.id === run).tag);
    // the marks on the scene: only two colours, whatever the alternative: violet = not in the baseline, grey = only in it
    const markTag = (run) => (run === BASE ? 'removed' : 'added');
    // marks: in an alternative, what the baseline does not have (its colour); in the baseline, what an
    // alternative leaves out (grey)
    const markOf = (run) => {
      const m = models[run], out = { ents: {}, msgs: {}, links: {} };
      const put = (k, tag) => { if (k.startsWith('link:')) out.links[k.slice(5)] = tag; else out.ents[k] = tag; };
      const keyOf = (ev) => `${ev.from}>${ev.to}:${ev.label}`;
      if (run === BASE) {
        for (const k of seen[BASE].ids) if (altRuns.some((r) => !seen[r].ids.has(k))) put(k, 'removed');
        m.steps.forEach((st) => { for (const ev of st.events) if (ev.kind === 'send' && altRuns.some((r) => !seen[r].msgs.has(keyOf(ev)))) out.msgs[ev.id] = 'removed'; });
      } else {
        for (const k of seen[run].ids) if (!seen[BASE].ids.has(k)) put(k, markTag(run));
        m.steps.forEach((st) => { for (const ev of st.events) if (ev.kind === 'send' && !seen[BASE].msgs.has(keyOf(ev))) out.msgs[ev.id] = markTag(run); });
      }
      return out;
    };
    // ghosts: what other runs have and this one does not, shown dimmed in this one (as it is at the end of that run)
    const lastAlive = (m, id) => { let k = m.snaps.length - 1; while (k > 0 && !(m.snaps[k].ents[id] && m.snaps[k].ents[id].alive)) k--; return m.snaps[k].ents[id] && m.snaps[k].ents[id].alive ? k : -1; };
    const ghostsOf = (run) => {
      const out = { ents: {}, links: {} };
      const from = run === BASE ? altRuns : [BASE];
      for (const o of from) {
        for (const id of seen[o].ids) {
          if (seen[run].ids.has(id)) continue;
          if (id.startsWith('link:')) { const lid = id.slice(5); if (!out.links[lid]) out.links[lid] = { of: models[o], tag: markTag(o) }; continue; }
          if (out.ents[id]) continue;
          const k = lastAlive(models[o], id);
          if (k < 0) continue;
          // shown from the step of this run that stands in the row where the other run creates it
          let fa = 0;
          while (fa < models[o].snaps.length && !(models[o].snaps[fa].ents[id] && models[o].snaps[fa].ents[id].alive)) fa++;
          let from = -1;
          if (fa > 0) {
            const ri = rows.findIndex((r) => r.runs[o] === fa - 1);
            from = models[run].steps.length;
            for (let r = Math.max(0, ri); r < rows.length; r++) if (rows[r].runs[run] >= 0) { from = rows[r].runs[run]; break; }
          }
          out.ents[id] = { of: models[o], k, tag: markTag(o), from };
        }
      }
      return out;
    };
    // an entity in the baseline and an alternative that ends differently: "baseline -> alternative"
    const changedOf = (run) => {
      const vs = run === BASE ? altRuns[0] : run;
      const lastA = models[vs].snaps[models[vs].snaps.length - 1].ents, lastB = B.snaps[B.snaps.length - 1].ents;
      const ents = {};
      for (const id of Object.keys(lastA)) if (lastB[id] && lastA[id].alive && lastB[id].alive && lastA[id].state !== lastB[id].state) ents[id] = { before: lastB[id].state, after: lastA[id].state };
      return { from: names[BASE], to: names[vs], ents };
    };
    const s0 = isDiff ? sc.source : null;
    const change = isDiff ? { title: s0.title || sc.title || '', pr: s0.pr != null ? String(s0.pr) : '', base: s0.base || '', head: s0.head || '', mode: s0.mode || 'files' } : null;
    const alt = {
      runs: RUNS, alternatives: altRuns, names, kinds, tags: Object.fromEntries(RUNS.map((r) => [r, r === BASE ? null : tagOf(r)])),
      models, rows, narration, isDiff, source: s0, change
    };
    for (const run of RUNS) {
      const m = models[run];
      if (!isDiff && sc.source) m.meta.source = sc.source;      // where the code references are (not a diff)
      m.decl = decl; m.order = order;
      m.branch = run;
      m.alt = alt;
      m.diffMark = markOf(run);
      m.ghosts = ghostsOf(run);
      m.changed = changedOf(run);
      m.meta.alt = true;
      m.meta.diff = isDiff;
      m.meta.run = run;
      m.meta.runName = names[run];
      m.meta.branchKind = m.meta.kind;
      m.meta.change = change;
      // each step: its row in the common list; common to all runs, changed (this run's variant differs from
      // another's) or only in this run; the runs that have a variant of it; its code
      m.steps.forEach((st, k) => {
        const ri = rows.findIndex((r) => r.runs[run] === k);
        const r = rows[ri];
        st.row = ri;
        st.variant = r.kind === 'common' ? 'common' : RUNS.filter((x) => r.runs[x] >= 0).length === 1 ? 'only' : 'changed';
        st.code = r.code[run] || [];
        st.transition = r.trans[run] || null;
      });
    }
    return { errors, warnings, model: models[altRuns[0]] };
  }

  // ---- Narration: how the alternatives are told. The player's user picks the mode; the scenario's is the default:
  // "inline" when it gives narration blocks, else "sequential".
  // "inline": the baseline's story, and after the baseline's steps from..to of a block the alternative's from..to,
  // between an intro and an outro phrase, then back to the baseline (blocks the scenario gives; for an alternative
  // without blocks, every stretch of steps where it differs, without phrases). "sequential": the whole baseline,
  // then each alternative from its step 1, no phrases.
  // Whether to give blocks is the author's choice (AGENTS.md recommends one); the compiler only checks the blocks.
  const NARRATION_MODES = ['inline', 'sequential'];
  function checkNarration(n, rows, RUNS, err) {
    if (n === undefined) return null;
    if (Array.isArray(n)) n = { blocks: n };
    if (!n || typeof n !== 'object') { err('narration', 'must be {"blocks": [{"alternative", "from", "to", "intro", "outro"}, ...]}'); return null; }
    for (const k of Object.keys(n)) if (!['mode', 'blocks'].includes(k)) err('narration', `unknown field "${k}" (blocks)`);
    const mode = n.mode === 'replay' ? 'sequential' : n.mode;
    if (mode !== undefined && !NARRATION_MODES.includes(mode)) err('narration', '"mode" is "inline" or "sequential" (optional: the default is inline with blocks, else sequential)');
    if (n.blocks !== undefined && !Array.isArray(n.blocks)) { err('narration', '"blocks" is a list of {"alternative", "from", "to", "intro", "outro"}'); return null; }
    const out = { mode: null, blocks: [] };
    (n.blocks || []).forEach((b, i) => {
      const w = `narration.blocks[${i}]`;
      if (!b || typeof b !== 'object') { err(w, 'must be an object'); return; }
      for (const k of Object.keys(b)) if (!['alternative', 'from', 'to', 'intro', 'outro'].includes(k)) err(w, `unknown field "${k}" (alternative, from, to, intro, outro)`);
      if (!RUNS.includes(b.alternative) || b.alternative === BASE) { err(w, `"alternative" is the id of an alternative (${RUNS.slice(1).map((r) => '"' + r + '"').join(', ')})`); return; }
      if (b.intro !== undefined && (typeof b.intro !== 'string' || !b.intro.trim())) err(w, '"intro": the phrase before the alternative ("А вот как было бы с фиксом.")');
      if (b.outro !== undefined && (typeof b.outro !== 'string' || !b.outro.trim())) err(w, '"outro": the phrase after it ("Возвращаемся к исходному исполнению.")');
      if (!Number.isInteger(b.from) || !Number.isInteger(b.to) || b.from < 1 || b.to < b.from || b.to > rows.length) { err(w, `"from" and "to": the step numbers (1..${rows.length}, as in "steps") the alternative is told for`); return; }
      if (!rows.slice(b.from - 1, b.to).some((r) => r.runs[b.alternative] >= 0)) err(w, `no step of "${b.alternative}" in steps ${b.from}..${b.to}`);
      out.blocks.push({ alternative: b.alternative, from: b.from, to: b.to, intro: b.intro ? b.intro.trim() : '', outro: b.outro ? b.outro.trim() : '', key: `narr-${String(i + 1).padStart(2, '0')}` });
    });
    for (const a of RUNS.slice(1)) {
      const bs = out.blocks.filter((b) => b.alternative === a);
      for (let i = 1; i < bs.length; i++) if (bs[i].from <= bs[i - 1].to) err('narration', `the blocks of "${a}" go in order and do not overlap (steps ${bs[i - 1].from}..${bs[i - 1].to} and ${bs[i].from}..${bs[i].to})`);
    }
    out.mode = mode || (out.blocks.length ? 'inline' : 'sequential');
    return out;
  }
  /** The stretches of steps (1-based rows, from..to) where an alternative differs from the baseline. */
  function diffRanges(alt, a) {
    const out = [];
    alt.rows.forEach((r, i) => {
      const differs = r.runs[a] >= 0 ? !r.same[a] : r.runs[BASE] >= 0;
      if (!differs) return;
      const last = out[out.length - 1];
      if (last && last.to === i) last.to = i + 1; else out.push({ from: i + 1, to: i + 1 });
    });
    return out.filter((b) => alt.rows.slice(b.from - 1, b.to).some((r) => r.runs[a] >= 0));
  }

  /**
   * The order of the story: a list of slots, each a step of a run ({t: 'step', run, k}) or a phrase of the narration
   * ({t: 'say', run, at, text, key}: the scene of `run` as it stands after its first `at` steps, while it is said).
   * opts: {run}: that run alone; {mode: 'inline' | 'sequential'} (default: the scenario's, else inline).
   */
  function narrationMode(alt) { return alt.narration ? alt.narration.mode : 'sequential'; }
  function story(alt, opts) {
    opts = typeof opts === 'string' ? { run: opts } : opts || {};
    const steps = (r) => alt.models[r].steps;
    const one = (r) => steps(r).map((s, k) => ({ t: 'step', run: r, k, row: s.row }));
    if (opts.run) return one(opts.run);
    const mode = opts.mode === 'sequential' || opts.mode === 'replay' ? 'sequential' : opts.mode === 'inline' ? 'inline' : narrationMode(alt);
    if (mode === 'sequential') return [].concat(one(BASE), ...alt.alternatives.map(one));
    const given = alt.narration ? alt.narration.blocks : [];
    let blocks = [];
    alt.alternatives.forEach((a, ai) => {
      const own = given.filter((b) => b.alternative === a);
      const bs = own.length ? own : diffRanges(alt, a).map((r) => ({ alternative: a, from: r.from, to: r.to, intro: '', outro: '' }));
      bs.forEach((b) => blocks.push(Object.assign({ ai }, b)));
    });
    blocks.sort((x, y) => x.to - y.to || x.ai - y.ai);
    const out = [], base = steps(BASE);
    let k = 0;
    for (const b of blocks) {
      while (k < base.length && base[k].row <= b.to - 1) { out.push({ t: 'step', run: BASE, k, row: base[k].row }); k++; }
      const as = steps(b.alternative);
      let j = as.findIndex((s) => s.row >= b.from - 1);
      if (j < 0) j = as.length;
      if (b.intro) out.push({ t: 'say', run: b.alternative, at: j, text: b.intro, key: b.key + '-intro' });
      for (; j < as.length && as[j].row <= b.to - 1; j++) out.push({ t: 'step', run: b.alternative, k: j, row: as[j].row });
      if (b.outro) out.push({ t: 'say', run: BASE, at: k, text: b.outro, key: b.key + '-outro' });
    }
    for (; k < base.length; k++) out.push({ t: 'step', run: BASE, k, row: base[k].row });
    return out;
  }

  /**
   * Alternatives: where step k of one run is in another (steps carry their row in the common list). A step the
   * other run has too maps to it (exact); a step only in this run maps to the next step of the other run after its
   * row, or, past the end, to the last one before it (exact: false). Returns {index, exact} or null when empty.
   */
  function mapStep(fromSteps, toSteps, k) {
    if (!toSteps.length || !fromSteps.length) return null;
    const row = fromSteps[Math.max(0, Math.min(fromSteps.length - 1, k))].row;
    const same = toSteps.findIndex((s) => s.row === row);
    if (same >= 0) return { index: same, exact: true };
    const next = toSteps.findIndex((s) => s.row > row);
    return { index: next >= 0 ? next : toSteps.length - 1, exact: false };
  }
  /** The common list as seen from one run: each row with this run's step index, or -1 (not in this run). */
  function rowsOf(alt, run) {
    const idx = {};
    alt.models[run].steps.forEach((s, k) => (idx[s.row] = k));
    return alt.rows.map((r, i) => ({ row: i, kind: r.kind, index: idx[i] != null ? idx[i] : -1, runs: r.runs, same: r.same }));
  }

  return { VERSION, KINDS, DIFF_KINDS, BASE, MAX_ALTS, ALT_TAGS, FIELDS, ACTOR_TYPES, OBJECT_TYPES, RELATION_TYPES, ACTOR_STATES, OPS, TONES, toneOf, compile, introOf, mapStep, rowsOf, story, diffRanges, narrationMode, NARRATION_MODES };
});
