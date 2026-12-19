/* execviz player: scenario list, player (play/pause/speed/step/scrub), 2D and 3D views, the code panel of a change.
 * ExecViz.mount(element, options) builds one player inside `element` and returns its API (README, "Embedding").
 * Everything lives under one root element (.execviz); the only global it adds is window.ExecViz. */
(function (global) {
  'use strict';
  const NS = (global.ExecViz = global.ExecViz || {});
  // where the player's files are (scenarios/, audio/): the folder above src/app.js, also under a rewritten base
  // (an editor's webview URI); options.base overrides it
  const SCRIPT_BASE = (() => {
    const s = typeof document !== 'undefined' ? document.currentScript : null;
    try { return s && s.src ? new URL('..', s.src).href : ''; } catch (e) { return ''; }
  })();
  const esc = (s) => String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

  function template(T) {
    // nspace: no header - the player shows the scenario it is told to (no list, no file picker, no text mode);
    // 2D/3D is at the left of the controls, SVG at the right. The list and the file input stay, hidden, for the code
    // that fills them.
    return `<div hidden><select class="ev-scenario"></select><input class="ev-open" type="file" accept=".json,application/json"></div>
  <main>
    <section class="ev-stage">
      <div class="ev-view3d"></div>
      <div class="ev-labels"></div>
      <div class="ev-viewterm"></div>
      <div class="ev-view2d"></div>
      <div class="ev-diffview" hidden></div>
      <div class="ev-dvsplit" title="${esc(T.dvsplitT)}"></div>
      <div class="ev-hbview"></div>
      <div class="ev-hbsplit" title="${esc(T.hbsplitT)}"></div>
      <div class="ev-runs" hidden>
        <div class="ev-runchips" title="${esc(T.runsT)}"></div>
        <div class="ev-narr seg" title="${esc(T.narrT)}"><button data-n="inline">${esc(T.narrInline)}</button><button data-n="sequential">${esc(T.narrSeq)}</button></div>
      </div>
      <div class="ev-scenectl">
        <button class="btn ev-resetview" title="${esc(T.resetT)}">⌖</button>
      </div>
      <div class="ev-hud">
        <div class="ev-caption"></div>
        <div class="ev-what" hidden></div>
        <div class="ev-notes"></div>
        <div class="ev-violations"></div>
      </div>
      <div class="ev-errors" hidden></div>
      <div class="ev-notice" hidden></div>
    </section>
    <aside>
      <h1 class="ev-title"></h1>
      <p class="ev-initial"></p>
      <ol class="ev-steps"></ol>
      <div class="legend">
        <span class="t-ok">● ${esc(T.legendOk)}</span><span class="t-good">✓ ${esc(T.legendGood)}</span><span class="t-progress">● ${esc(T.legendProgress)}</span><span class="t-warn">● ${esc(T.legendWarn)}</span><span class="t-bad">● ${esc(T.legendBad)}</span>
      </div>
    </aside>
  </main>
  <footer>
    <button class="btn ev-mode" title="${esc(T.modeT)}">2D</button>
    <button class="btn toggle ev-voice" title="${esc(T.voiceT)}">🔊 ${esc(T.voice)}</button>
    <button class="btn toggle on ev-codebtn" title="${esc(T.codeT)}" hidden>&lt;/&gt; ${esc(T.code)}</button>
    <button class="btn toggle ev-hbbtn" title="${esc(T.hbT)}" hidden>⇄ HB</button>
    <button class="btn toggle ev-hb3dbtn" title="${esc(T.hb3dT)}" hidden>HB 3D</button>
    <button class="btn toggle ev-stepmode" title="${esc(T.stepT)}">${esc(T.step)}</button>
    <button class="btn play ev-play" title="${esc(T.play)}">▶</button>
    <input class="ev-scrub" type="range" min="0" max="1" step="0.001" value="0">
    <span class="ev-counter">0:00 / 0:00</span>
    <label class="speedl"><span>${esc(T.speed)}</span> <select class="ev-speed" title="${esc(T.speedT)}"></select></label>
    <button class="btn ev-svg" title="${esc(T.svgT)}">SVG ⤓</button>
  </footer>`;
  }

  function mount(container, options) {
  if (typeof container === 'string') container = document.querySelector(container);
  if (!container) throw new Error('ExecViz.mount: no container element');
  const { dsl, engine, render2d, render3d, hb, embed } = NS;
  const O = embed.parseOptions(null, null, options || {});
  const T = embed.strings(O.lang);
  // a base given as a path (/viz/data/) is of this page's origin: new URL needs it absolute
  const BASE = (() => { const b = O.base || SCRIPT_BASE; try { return b ? new URL(b, location.href).href : b; } catch (e) { return b; } })();
  const url = (p) => { try { return BASE ? new URL(p, BASE).href : p; } catch (e) { return p; } };
  // the voice-over files: audio/<ID>/... next to the player, or under options.audioBase
  const audioUrl = (p) => {
    try { return O.audioBase ? new URL(String(p).replace(/^audio\//, ''), O.audioBase.replace(/\/?$/, '/')).href : url(p); } catch (e) { return p; }
  };
  // the browser must not play a cached clip or read a cached voice.js after a new voice-over: a version in the URL
  // (a clip: from its text and length, which change when it is made again; voice.js and code: the load time)
  const fresh = (u, v) => { try { const x = new URL(u, document.baseURI); x.searchParams.set('v', v); return x.href; } catch (e) { return u; } };
  const clipStamp = (s) => { let h = 2166136261; for (const ch of `${s.file}|${s.dur}|${s.text}`) h = Math.imul(h ^ ch.codePointAt(0), 16777619) >>> 0; return h.toString(36); };
  const store = {
    get: (k) => { if (!O.storage) return null; try { return localStorage.getItem('execviz.' + k); } catch (e) { return null; } },
    set: (k, v) => { if (!O.storage) return; try { localStorage.setItem('execviz.' + k, v); } catch (e) { /* file:// may forbid storage */ } }
  };
  const root = document.createElement('div');
  root.className = 'execviz';
  root.tabIndex = -1;
  root.innerHTML = template(T);
  root.dataset.mode = '3d';
  root.dataset.theme = O.theme;
  root.dataset.codepanel = O.codePanel;
  root.lang = O.lang;
  container.appendChild(root);
  const $ = (s) => root.querySelector(s);
  const $$ = (s) => root.querySelectorAll(s);
  // listeners on window / document, removed by destroy()
  const offs = [];
  const listen = (target, ev, f, opt) => { target.addEventListener(ev, f, opt); offs.push(() => target.removeEventListener(ev, f, opt)); };
  // events for the host: player.on(name, cb), and a postMessage to the parent frame when options.messages
  const subs = {};
  function emit(name, payload) {
    for (const cb of (subs[name] || []).slice()) { try { cb(payload); } catch (e) { setTimeout(() => { throw e; }); } }
    if (O.messages || O.post) post(embed.eventMessage(name, payload));
  }
  function post(msg) {
    try {
      if (typeof O.post === 'function') O.post(msg);
      else if (global.parent && global.parent !== global) global.parent.postMessage(msg, O.targetOrigin || '*');
    } catch (e) { /* no parent to tell */ }
  }

  const SECONDS_PER_STEP = engine.TIMING.step;   // a step without voice-over, at 1×
  const INTRO_SECONDS = engine.TIMING.intro;     // one actor of the intro without voice-over, at 1×
  const VOICE_PAUSE = engine.TIMING.voicePause;  // silence after the voice-over before the next step
  const SPEEDS = [0.25, 0.5, 1, 1.25, 1.5, 2, 4];
  const scenarios = Array.isArray(O.scenarios) ? O.scenarios.slice() : [];

  const SAY_SECONDS = 3;   // a phrase of the narration without voice-over, at 1×
  const st = { idx: 0, model: null, L: null, pos: 0, sp: 0, story: [], say: null, alt: null, single: null, narr: 'inline', playing: false, speed: 1, mode: '3d', view3d: null, last: 0, errors: [], stepMode: false, voiceOn: true, voice: null, audioK: null, ip: 0, autoZoom: true, view2d: null, hb: 'auto', hb3d: false };
  // One timeline: the actor intro comes first, as steps 0.1, 0.2, … (st.ip runs 0..M, M = intro length), then the
  // story: its slots in order (st.sp runs 0..S). A slot is a step of a run, or a phrase of the narration said over
  // the scene of a run (alternatives: the story may go from the baseline to an alternative and back; dsl.story).
  // While st.ip < M, st.sp is 0. Global position G = st.ip + st.sp; st.pos is the position in the current run.
  const M = () => (st.model ? st.model.intro.length : 0);
  const S = () => st.story.length;
  const total = () => (st.model ? M() + S() : 0);
  const G = () => st.ip + st.sp;
  function setG(g) {
    g = Math.max(0, Math.min(total(), g));
    if (g < M()) { st.ip = g; st.sp = 0; } else { st.ip = M(); st.sp = g - M(); }
    applySlot();
  }
  const slotAt = (sp) => { const n = S(); if (!n) return { i: -1, f: 0 }; const i = Math.min(n - 1, Math.floor(sp + 1e-9)); return { i, f: Math.max(0, Math.min(1, sp - i)) }; };
  // the slot at st.sp decides the run on screen and the position in it
  function applySlot() {
    if (!st.model || !S()) return;
    const { i, f } = slotAt(st.sp);
    const s = st.story[i];
    if (st.alt && s.run && s.run !== st.branch) useRun(s.run);
    st.say = st.ip >= M() && s.t === 'say' ? s : null;
    st.pos = st.ip < M() ? 0 : s.t === 'say' ? s.at : s.k + f;
  }
  // the slot of step k of a run in the story (-1: the story does not tell it)
  const slotOf = (run, k) => st.story.findIndex((s) => s.t === 'step' && (s.run || null) === (run || null) && s.k === k);
  // the intro item on screen: the one playing, or the last one finished while the steps have not started
  function introShown() { return st.model && st.pos === 0 && st.ip > 0 ? Math.min(M(), Math.ceil(st.ip - 1e-9)) - 1 : -1; }

  // ---- UI wiring ----
  const sel = $('.ev-scenario');
  function fillList() {
    sel.innerHTML = scenarios.map((s, i) => `<option value="${i}">${esc(s.id || '')} — ${esc(s.title)}</option>`).join('');
  }
  fillList();

  const speedSel = $('.ev-speed');
  speedSel.innerHTML = SPEEDS.map((v) => `<option value="${v}"${v === 1 ? ' selected' : ''}>${v}×</option>`).join('');
  speedSel.onchange = () => { st.speed = +speedSel.value; };
  sel.onchange = () => load(+sel.value);
  $('.ev-play').onclick = () => toggle();
  $('.ev-scrub').oninput = (e) => seek(fromBar(+e.target.value));   // seeking never pauses
  const stepBtn = $('.ev-stepmode');
  function setStepMode(on) {
    st.stepMode = !!on;
    stepBtn.classList.toggle('on', st.stepMode);
    stepBtn.setAttribute('aria-pressed', String(st.stepMode));
    store.set('stepMode', st.stepMode ? '1' : '0');
    if (st.stepMode && st.playing && st.stopAt == null) st.stopAt = Math.min(total(), Math.floor(G() + 1e-6) + 1);
  }
  stepBtn.onclick = () => setStepMode(!st.stepMode);

  // ---- voice-over (audio/<ID>/voice.js + step-NN.ogg or .wav, made by tools/voice.py) ----
  const voiceBtn = $('.ev-voice');
  // ?debug=audio: every clip decision in the console
  const dbgAudio = !!O.debugAudio;
  let dbgLast;
  const dbg = (...x) => { if (dbgAudio) console.log('[execviz audio]', ...x); };
  // one preloaded <audio> per step, so a step starts without a decode delay
  let players = {};                // run ('' without alternatives) -> one <audio> per step of that run
  let sayPlayers = {};             // a narration phrase's key -> its <audio>
  let introPlayers = [];           // the intro: one recording per introduced actor (voice.intro)
  // st.audioK: a slot of the story (its index), or 'i<k>' for intro item k
  const playerOf = (key) => (key == null ? null : typeof key === 'string' ? introPlayers[+key.slice(1)] : voiceSlot(key) ? voiceSlot(key).a : null);
  const curPlayer = () => playerOf(st.audioK);
  const allAudio = new Set();
  function buildPlayers() {
    for (const a of allAudio) { a.pause(); a.removeAttribute('src'); a.load(); }
    allAudio.clear();
    // a step plays only when its recording was made from the step text on screen now: never another scenario's
    // voice, never a stale one after the text was edited (voice.js from before 'src' was added: by step count)
    const make = (s) => {
      if (!s.file) return null;
      const a = new Audio(); a.preload = 'auto'; a.src = fresh(audioUrl(s.file), clipStamp(s)); a.load(); allAudio.add(a);
      // the file decides how long the step lasts: a recording swapped in by hand keeps the timing right
      a.addEventListener('loadedmetadata', () => { if (Number.isFinite(a.duration) && a.duration > 0 && Math.abs(a.duration - s.dur) > 0.05) s.dur = a.duration; });
      return a;
    };
    players = {}; sayPlayers = {};
    const stale = [];
    for (const run of st.alt ? st.alt.runs : ['']) {
      const steps = st.voice && st.model ? vStepsOf(run) : [];
      const ms = st.model ? (run ? st.alt.models[run] : st.model).steps : [];
      const legacy = steps.every((s) => s.src == null);
      players[run] = steps.map((s, k) => (k < ms.length && (legacy ? steps.length === ms.length : s.src === ms[k].text) ? make(s) : null));
      // a step without its recording stays silent: say which and why, in the console (no error otherwise)
      const silent = ms.map((m, k) => (players[run][k] ? null : !steps[k] ? `${k + 1} (no recording)` : `${k + 1} (made from other text)`)).filter(Boolean);
      if (st.voice && silent.length) {
        stale.push(`${run || 'steps'}: ${silent.join(', ')}`);
        if (dbgAudio) silent.forEach((x) => { const k = parseInt(x, 10) - 1; dbg('silent', run || '-', x, 'on screen:', JSON.stringify(ms[k].text), 'recorded:', JSON.stringify(steps[k] ? steps[k].src : null)); });
      }
    }
    st.voiceStale = stale.length;
    if (stale.length) console.warn(`execviz: the voice-over of ${(st.model && st.model.meta.id) || 'this scenario'} does not match the step texts, these stay silent: ${stale.join('; ')}. Remake it: python tools/voice.py ${(st.model && st.model.meta.id) || 'ID'}`);
    const said = st.voice && st.voice.narration ? st.voice.narration : {};
    for (const s of st.story) if (s.t === 'say' && said[s.key] && said[s.key].src === s.text) sayPlayers[s.key] = make(said[s.key]);
    const mi = st.model ? st.model.intro : [];
    introPlayers = (st.voice && st.model && st.voice.intro ? st.voice.intro : []).map((s, k) => (k < mi.length && s.src === mi[k].text ? make(s) : null));
    if (st.voice && !Object.values(players).some((a) => a.some(Boolean)) && !introPlayers.some(Boolean)) st.voice = null;
  }
  const voiceTried = {};
  function voiceFor(id) { const v = id ? (global.EXECVIZ_VOICE || {})[id] : null; return v && (!v.id || v.id === id) ? v : null; }
  function updateVoiceBtn() {
    const has = !!st.voice;
    voiceBtn.classList.toggle('on', has && st.voiceOn);
    voiceBtn.classList.toggle('none', !has);
    voiceBtn.disabled = !has;
    voiceBtn.textContent = (has && st.voiceOn ? '🔊 ' : '🔈 ') + T.voice;
    voiceBtn.title = has ? `Voice-over (V): ${st.voice.speaker}, ${st.voice.effect}` + (st.voiceStale ? ` · some steps stay silent: their text changed after the recording (python tools/voice.py ${st.model.meta.id})` : '') : 'No voice-over for this scenario. Make one: python tools/voice.py ' + ((st.model && st.model.meta.id) || 'ID');
  }
  function attachVoice(id) {
    stopAudio();
    st.voice = voiceFor(id);
    buildPlayers();
    updateVoiceBtn();
    if (st.voice || !id || voiceTried[id]) return;
    voiceTried[id] = true;
    // ?voice=NAME plays a second take, audio/<ID>.NAME/ (tools/voice.py --variant NAME), where one exists
    const variant = String(O.voiceVariant || '').replace(/[^\w-]/g, '');
    const load = (dir, fallback) => {
      const s = document.createElement('script');
      s.src = fresh(audioUrl(`audio/${encodeURIComponent(dir)}/voice.js`), Date.now().toString(36));   // never a cached voice.js
      s.onload = () => { if (st.model && st.model.meta.id === id) { st.voice = voiceFor(id); buildPlayers(); updateVoiceBtn(); } };
      s.onerror = () => { s.remove(); if (fallback) load(fallback); };
      document.head.appendChild(s);
    };
    if (variant) load(`${id}.${variant}`, id); else load(id);
  }
  function setVoiceOn(on) {
    st.voiceOn = !!on;
    store.set('voice', st.voiceOn ? '1' : '0');
    if (!st.voiceOn) stopAudio();
    updateVoiceBtn();
  }
  voiceBtn.onclick = () => setVoiceOn(!st.voiceOn);
  function stopAudio() { const a = curPlayer(); if (a) a.pause(); st.audioK = null; st.voiceWait = 0; }
  const audioRate = () => Math.max(0.5, Math.min(2, st.speed));
  // alternatives: each run has its own recordings (voice.runs[run]: the common steps, then the run's own; an older
  // voice.js: voice.now / voice.after)
  function vStepsOf(run) {
    const v = st.voice;
    if (!v) return [];
    if (!run) return v.steps || [];
    if (v.runs && v.runs[run]) return v.runs[run].steps || [];
    const old = run === 'baseline' ? v.now : v[run];
    return (old && old.steps) || (run === st.alt.alternatives[0] && !v.now ? v.steps || [] : []);
  }
  // the recording of a slot of the story: {a: <audio>, dur}
  function voiceSlot(i) {
    const s = st.story[i];
    if (!s || !st.voiceOn || !st.voice) return null;
    if (s.t === 'say') { const v = st.voice.narration && st.voice.narration[s.key]; return v && v.dur && sayPlayers[s.key] ? { a: sayPlayers[s.key], dur: v.dur } : null; }
    const run = s.run || '', v = vStepsOf(s.run)[s.k], a = players[run] && players[run][s.k];
    return a && v && v.dur ? { a, dur: v.dur } : null;
  }
  function voiceIntro(k) { return st.voiceOn && st.voice && introPlayers[k] && st.voice.intro[k] && st.voice.intro[k].dur ? st.voice.intro[k] : null; }
  // real seconds of intro item k: its voice plus a pause, at least INTRO_SECONDS
  function introLen(k) {
    const base = INTRO_SECONDS / st.speed;
    const v = voiceIntro(k);
    return v ? Math.max(base, v.dur / audioRate() + VOICE_PAUSE / st.speed) : base;
  }
  const inIntro = () => !!st.model && st.ip < M();
  // real seconds of slot i of the story (a step, or a phrase), at the current speed
  // a step with an exchange (a request, then its response) is longer: its messages fly one after the other
  function phaseK(i) {
    const s = st.story[i];
    if (!s || s.t === 'say' || !st.model) return 1;
    const m = s.run && st.alt ? st.alt.models[s.run] : st.model, step = m && m.steps[s.k];
    return engine.phaseK(step);
  }
  function stepLen(i) {
    const s = st.story[i];
    const base = (s && s.t === 'say' ? SAY_SECONDS : SECONDS_PER_STEP * phaseK(i)) / st.speed;
    const v = voiceSlot(i);
    return v ? Math.max(base, v.dur / audioRate() + VOICE_PAUSE / st.speed) : base;
  }
  const isSay = (i) => !!(st.story[i] && st.story[i].t === 'say');
  // [seconds played, seconds in all] of the whole timeline (intro + story), at 1×
  function timeAt() {
    let cur = 0, tot = 0;
    const m = M(), n = S(), sp = st.speed;
    // how far into each part we are (a fraction of its time at the current speed), then its length at 1×
    const fi = [], fs = [];
    for (let k = 0; k < m; k++) fi.push(st.ip >= k + 1 ? 1 : st.ip > k ? st.ip - k : 0);
    for (let i = 0; i < n; i++) { const L = stepLen(i); fs.push(st.ip < m ? 0 : st.sp >= i + 1 ? 1 : st.sp > i ? slotT(st.sp - i, i, L) / L : 0); }
    st.speed = 1;
    try {
      for (let k = 0; k < m; k++) { const L = introLen(k); tot += L; cur += fi[k] * L; }
      for (let i = 0; i < n; i++) { const L = stepLen(i); tot += L; cur += fs[i] * L; }
    } finally { st.speed = sp; }
    return [cur, tot];
  }
  const mmss = (s) => { s = Math.max(0, Math.round(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
  // the slot's clock: a step animates, then holds; a phrase runs evenly
  const slotT = (u, i, len) => (isSay(i) ? u * len : engine.stepT(u, len, Math.min(animLen() * phaseK(i), len)));
  const slotU = (t, i, len) => (isSay(i) ? Math.min(1, t / len) : engine.stepU(t, len, Math.min(animLen() * phaseK(i), len)));
  const TRANSITION_LEAD = 1.25;  // s before the end of a step (at 1×): its transition (350 ms blink + 500 ms ring onto the tab + 350 ms tab blink, or a 350 ms scroll)
  // the code view's transition runs at the playback speed, like the steps and the voice
  // the call that leads on is held long enough to be seen (800 ms) before the code moves on
  const transOpts = () => ({ blink: 800 / st.speed, ring: 500 / st.speed, tab: 350 / st.speed, scroll: 350 / st.speed });
  const animLen = () => (SECONDS_PER_STEP * engine.TRANSITION) / st.speed;
  // keep the audio in step with the position: playing while the voice of the current step lasts
  // The step clock waits for its audio to actually start (st.voiceWait), so the first word is never cut.
  function startAudio(a, t) {
    dbg('play', st.audioK, a.src.split('/').slice(-2).join('/'), 'from', t.toFixed(2) + 's', 'rate', audioRate(), 'muted', a.muted, 'volume', a.volume);
    a.playbackRate = audioRate(); a.preservesPitch = true;
    try { a.currentTime = t; } catch (e) { /* not loaded yet: starts from 0 */ }
    st.voiceWait = performance.now();
    const done = () => { st.voiceWait = 0; };
    a.addEventListener('playing', done, { once: true });
    a.play().catch((e) => { console.warn('execviz: a voice clip did not play, going on without it:', a.src, e && e.message); done(); });
  }
  function syncVoice() {
    const cur = curPlayer();
    const stop = () => { if (cur && !cur.paused) cur.pause(); st.voiceWait = 0; };
    let key, v, t;
    if (inIntro()) {
      const k = Math.floor(st.ip + 1e-9);
      key = 'i' + k; v = st.playing ? voiceIntro(k) : null; t = (st.ip - k) * introLen(k) * audioRate();
    } else {
      key = slotAt(st.sp).i;
      v = st.playing && key >= 0 && st.sp < S() ? voiceSlot(key) : null;
      t = v ? slotT(st.sp - key, key, stepLen(key)) * audioRate() : 0;
    }
    const a = playerOf(key);
    if (dbgAudio && st.playing && key !== dbgLast) { dbgLast = key; dbg('slot', key, v ? 'has voice ' + v.dur + 's' : 'no voice', a ? '' : '(no player)', inIntro() ? 'intro' : st.story[key] ? JSON.stringify({ t: st.story[key].t, run: st.story[key].run, k: st.story[key].k, key: st.story[key].key }) : ''); }
    if (!v || !a) return stop();
    if (t >= v.dur - 0.02) return stop();
    if (st.audioK !== key) { if (cur) cur.pause(); st.audioK = key; startAudio(a, t); return; }
    if (st.voiceWait) return;
    if (a.paused) { startAudio(a, t); return; }
    a.playbackRate = audioRate(); a.preservesPitch = true;
    if (Math.abs(a.currentTime - t) > 0.35) a.currentTime = t;   // after a seek or a speed change
  }

  // scrub bar in real time: a long voiced step takes a long stretch of the bar, at an even pace
  // the intro items take one unit of the bar each, like steps
  function toBar(g) {
    if (g < M()) return g;
    return M() + stepBar(g - M());
  }
  function fromBar(x) {
    if (x < M()) return x;
    return M() + barStep(x - M());
  }
  function stepBar(pos) {
    const n = S();
    const k = Math.min(n - 1, Math.floor(pos + 1e-9));
    if (k < 0 || pos >= n) return pos;
    const len = stepLen(k);
    return k + slotT(pos - k, k, len) / len;
  }
  function barStep(x) {
    const n = S();
    const k = Math.min(n - 1, Math.floor(x + 1e-9));
    if (k < 0 || x >= n) return x;
    const len = stepLen(k);
    return k + slotU((x - k) * len, k, len);
  }
  $('.ev-mode').onclick = () => setMode(st.mode === '3d' ? '2d' : '3d');
  // the terminal view: the same 3D scene drawn with Unicode characters (src/renderterm.js)
  // the 2D animation as one self-contained SVG (captions, no sound), timed like the player at 1×
  $('.ev-svg').onclick = () => {
    if (!st.model || !NS.svgexport) return;
    const svg = NS.svgexport.exportSVG(st.model, st.L, { voice: st.voiceOn && st.voice ? Object.assign({}, st.voice, { steps: vStepsOf(st.alt ? st.branch : null) }) : null });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }));
    a.download = (st.model.meta.id || 'scenario') + (st.alt ? '.' + st.branch : '') + '.svg';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  };
  $('.ev-open').onchange = (e) => { const f = e.target.files[0]; if (f) readFile(f); e.target.value = ''; };
  root.addEventListener('dragover', (e) => { e.preventDefault(); root.classList.add('drop'); });
  root.addEventListener('dragleave', () => root.classList.remove('drop'));
  root.addEventListener('drop', (e) => { e.preventDefault(); root.classList.remove('drop'); const f = e.dataTransfer.files[0]; if (f) readFile(f); });
  // Space is play/pause wherever the focus is (a focused button must not also get "clicked")
  const isSpace = (e) => e.code === 'Space' || e.key === ' ';
  const keysHere = (e) => O.keyboard === 'global' || (O.keyboard === 'focus' && (root.contains(e.target) || root.contains(document.activeElement)));
  listen(root, 'mousedown', (e) => { if (O.keyboard === 'focus' && !e.target.closest('input, select, textarea, a')) root.focus({ preventScroll: true }); });
  listen(global, 'keydown', (e) => {
    if (!isSpace(e) || !keysHere(e)) return;
    e.preventDefault(); e.stopPropagation();
    if (!e.repeat) toggle();
  }, true);
  listen(global, 'keyup', (e) => { if (isSpace(e) && keysHere(e)) { e.preventDefault(); e.stopPropagation(); } }, true);
  listen(global, 'keypress', (e) => { if (isSpace(e) && keysHere(e)) { e.preventDefault(); e.stopPropagation(); } }, true);
  $$('footer .btn').forEach((b) => b.addEventListener('mouseup', () => b.blur()));
  listen(document, 'keydown', (e) => {
    if (e.target.tagName === 'SELECT' || e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA' || !keysHere(e)) return;
    if (e.key === 'ArrowRight') stepBy(1);
    else if (e.key === 'ArrowLeft') stepBy(-1);
    else if (e.key === '+' || e.key === '=') changeSpeed(1);
    else if (e.key === '-') changeSpeed(-1);
    else if (e.key === 's' || e.key === 'S') setStepMode(!st.stepMode);
    else if (e.key === 'v' || e.key === 'V') setVoiceOn(!st.voiceOn);
    else if ((e.key === ']' || e.key === '[') && st.view3d) { st.view3d.setLabelScale(st.view3d.getLabelScale() * (e.key === ']' ? 1.15 : 1 / 1.15)); draw(0); }
    else if (e.key === 'm') setMode(st.mode === '3d' ? '2d' : '3d');
    else if ((e.key === 'k' || e.key === 'K') && st.diff) setCodeOn(!st.codeOn);
    else if (e.key === 'h' || e.key === 'H') toggleHB();
    else if (e.key === 'g' || e.key === 'G') toggleHB3d();
    else if ((e.key === 'd' || e.key === 'D') && st.alt) setBranch(st.alt.runs[(st.alt.runs.indexOf(st.branch) + 1) % st.alt.runs.length]);
    else if ((e.key === 'n' || e.key === 'N') && st.alt) setNarration(st.single || st.narr === 'sequential' ? 'inline' : 'sequential');
    else if (e.key === 'Home') seek(0);
    else if (e.key === 'End') seek(total());
    else if ((e.key === 'F7' || e.key === 'F6') && st.diff) { e.preventDefault(); dv.nav(e.key === 'F7' ? 1 : -1); }
    else if (e.key === 'c' || e.key === 'C') resetView();
  });

  // ---- the happens-before panel: the run so far as lanes and arrows, over the upper part of the stage (both
  // modes), built step by step. H toggles it; a proof shows it from the start. G toggles the same graph inside the
  // 3D scene (threads up from the blocks, time going up).
  const hasHB = () => !!(st.model && st.model.hb && st.model.hb.events.length);
  function hbShown() {
    // decided once per scenario (on for a proof, or a change with a proof run), then only H / the button change it:
    // switching now / after or seeking never shows or hides the panel
    return !!st.hbAny && st.hb === 'on';
  }
  function drawHB(fr) {
    const on = hbShown(fr);
    const step = fr.introText != null || !fr.caption ? -1 : fr.caption - 1;
    $('.ev-hbbtn').classList.toggle('on', on);
    const on3d = !!(st.hb3d && hasHB() && st.mode === '3d' && st.view3d);   // a boolean: toggle(cls, undefined) flips the class
    $('.ev-hb3dbtn').classList.toggle('on', on3d);
    if (st.view3d) st.view3d.setHB(on3d ? { step, final: !!fr.final } : null);
    if (root.dataset.hb !== (on ? '1' : '')) {
      root.dataset.hb = on ? '1' : '';
      if (st.view3d) st.view3d.resize();   // the scene gets the space below the panel
    }
    const el = $('.ev-hbview');
    if (!on) return;
    const key = st.idx + ':' + (st.diff ? st.branch : '') + ':' + step + ':' + (fr.final ? 'f' : '');
    if (el._k !== key) {
      el.innerHTML = '<div class="hbl"></div>' + hb.renderHB(st.model, { step: fr.final ? undefined : step, upto: true });
      el._k = key;
      // lane names stay at the left edge while the picture scrolls
      const svg0 = el.querySelector('svg'), names = el.querySelector('.hbl');
      if (svg0) {
        // fill the panel's height, but never shrink the text below a readable size: then the panel scrolls
        const nat = svg0.viewBox.baseVal.height;   // nor blow a small graph up to huge letters
        svg0.style.height = Math.max(Math.min(el.clientHeight - 2, nat * 1.5), nat * 0.85) + 'px';
        const k0 = svg0.clientHeight / svg0.viewBox.baseVal.height;
        // positions through the CSSOM, not a style attribute in markup: a strict CSP (an editor's webview) allows this
        names.replaceChildren(...[...svg0.querySelectorAll('[data-lane]')].map((t) => {
          const s = document.createElement('span');
          s.textContent = t.textContent; s.style.top = ((t.y.baseVal[0].value - 4) * k0 - 8) + 'px';
          return s;
        }));
      }
      // keep the step in play in sight: the picture is drawn at a readable size and scrolls sideways
      const svg = el.querySelector('svg'), band = el.querySelector(`[data-step="${step}"]`);
      if (svg && band && !fr.final) {
        const k = svg.clientHeight / svg.viewBox.baseVal.height;
        const x = band.x.baseVal.value * k, w = band.width.baseVal.value * k;
        el.scrollLeft = Math.max(0, x + w / 2 - el.clientWidth / 2);
      }
    }
  }
  function toggleHB() { st.hb = hbShown() ? 'off' : 'on'; draw(0); }
  $('.ev-hbbtn').onclick = toggleHB;
  function toggleHB3d() { st.hb3d = !st.hb3d; if (st.view3d) st.view3d.resetView(); draw(0); }
  $('.ev-hb3dbtn').onclick = toggleHB3d;
  // the splitter under the panel: drag to give the panel more or less of the stage (15%…80%), remembered
  const stage = $('.ev-stage');
  function setHBSize(p) {
    st.hbSize = Math.max(15, Math.min(80, p));
    stage.style.setProperty('--hbh', st.hbSize.toFixed(1) + '%');
    if (st.view3d) st.view3d.resize();
  }
  { const v = +store.get('hbSize'); if (v) setHBSize(v); }
  let hbDrag = false;
  $('.ev-hbsplit').addEventListener('mousedown', (e) => { if (e.button === 0) { hbDrag = true; root.classList.add('hbdrag'); e.preventDefault(); } });
  listen(global, 'mousemove', (e) => {
    if (!hbDrag) return;
    const r = stage.getBoundingClientRect();
    // in a change the panel is at the bottom (the code is on top)
    setHBSize((st.diff ? (r.bottom - e.clientY) / r.height : (e.clientY - r.top) / r.height) * 100);
    if (st.mode === '2d') draw(0);
  });
  listen(global, 'mouseup', () => {
    if (!hbDrag) return;
    hbDrag = false; root.classList.remove('hbdrag');
    store.set('hbSize', String(st.hbSize));
    const el = $('.ev-hbview'); el._k = null; draw(0);   // redraw the panel at its new height
  });
  // ---- alternatives: the chips of the runs (top right; the one on screen lit, a click shows that run alone) and
  // the narration mode (inline: the alternatives told inside the baseline's story; sequential: one run after the other)
  for (const b of $$('.ev-narr button')) b.onclick = () => setNarration(b.dataset.n);
  function showRuns() {
    const box = $('.ev-runs');
    box.hidden = !st.alt;
    if (!st.alt) return;
    const chips = $('.ev-runchips');
    const key = st.alt.runs.join('|');
    if (chips._k !== key) {
      chips._k = key;
      chips.innerHTML = st.alt.runs.map((r) => `<button class="chip t-${st.alt.tags[r] || 'base'}" data-r="${esc(r)}" title="${esc(T.runT(st.alt.names[r], st.alt.kinds[r]))}"><i></i>${esc(st.alt.names[r])}</button>`).join('');
      for (const b of chips.querySelectorAll('button')) b.onclick = () => setBranch(b.dataset.r);
    }
    for (const b of chips.querySelectorAll('button')) { b.classList.toggle('on', b.dataset.r === st.branch); b.classList.toggle('only', st.single === b.dataset.r); }
    for (const b of $$('.ev-narr button')) b.classList.toggle('on', !st.single && b.dataset.n === st.narr);
    // a caption at the top of the scene keeps clear of the chips: their width, measured
    const w = box.offsetWidth;
    if (w) root.style.setProperty('--runsw', (w + 24) + 'px');
  }
  // the scene's background follows the run on screen: baseline dark blue, alternative 1 violet, 2 emerald (1 s)
  // [background r, g, b (0..255), board multipliers r, g, b]
  const TINTS = { base: [5, 8, 12, 1, 1, 1], added: [26, 10, 44, 3.4, 0.5, 1.35], added2: [4, 32, 24, 0.4, 1.55, 0.85] };
  st.tint = { from: TINTS.base, to: TINTS.base, t0: 0 };
  function tintNow() {
    const a = st.tint, k = Math.min(1, (performance.now() - a.t0) / 1000), e = k * k * (3 - 2 * k);
    return a.from.map((v, i) => v + (a.to[i] - v) * e);
  }
  function tintTo(run, now) {
    const to = TINTS[(st.alt && run && st.alt.tags[run]) || 'base'];
    st.tint = now ? { from: to, to, t0: 0 } : { from: tintNow(), to, t0: performance.now() };
  }
  const tinting = () => performance.now() - st.tint.t0 < 1000;
  // a change: the code panel can be switched off (K); the scene then takes its space; remembered
  st.codeOn = true;
  st.codeOn = O.code !== false && store.get('code') !== '0';
  function setCodeOn(on) {
    st.codeOn = on;
    store.set('code', on ? '1' : '0');
    applyCode();
    draw(0);
  }
  function applyCode() {
    const on = !!(st.diff && st.codeOn);
    root.dataset.code = on ? '1' : '';
    $('.ev-codebtn').classList.toggle('on', on);
    $('.ev-codebtn').hidden = !st.diff;
    if (st.view3d) st.view3d.resize();
  }
  $('.ev-codebtn').onclick = () => setCodeOn(!st.codeOn);
  // a change: the code panel on top, its own splitter (20%…75% of the stage), remembered
  function setDVSize(p) {
    st.dvSize = Math.max(20, Math.min(75, p));
    stage.style.setProperty('--dvh', st.dvSize.toFixed(1) + '%');
    if (st.view3d) st.view3d.resize();
  }
  { const v = +store.get('dvSize'); if (v) setDVSize(v); }
  let dvDrag = false;
  $('.ev-dvsplit').addEventListener('mousedown', (e) => { if (e.button === 0) { dvDrag = true; root.classList.add('hbdrag'); e.preventDefault(); } });
  listen(global, 'mousemove', (e) => {
    if (!dvDrag) return;
    const r = stage.getBoundingClientRect();
    setDVSize(((e.clientY - r.top) / r.height) * 100);
    if (st.mode === '2d') draw(0);
  });
  listen(global, 'mouseup', () => {
    if (!dvDrag) return;
    dvDrag = false; root.classList.remove('hbdrag');
    store.set('dvSize', String(st.dvSize));
    draw(0);
  });

  // ---- zoom: by default the view follows the step (the frame its action is in); the user can zoom by hand
  // (wheel, drag; in 3D the orbit controls) and get the automatic view back with C or a double click
  function setAutoZoom(on) {   // the automatic view is always on; kept for scripts
    st.autoZoom = on;
    resetView();
  }
  // back to the automatic view (C, double click, the ⌖ button): a quick flight, 350 ms ease-out
  const RESET_MS = 350;
  function resetView() {
    if (st.view2d) st.v2anim = { from: st.view2d, t0: performance.now() };
    st.view2d = null;
    if (st.view3d && st.view3d.resetView) st.view3d.resetView();
    if (st.viewTerm) st.viewTerm.resetView();
    draw(0);
  }
  // the 2D viewBox while flying back: from the manual one to the one the automatic view picks for this frame
  function view2dFor(fr) {
    if (st.view2d) return st.view2d;
    const a = st.v2anim;
    if (!a) return null;
    const k = Math.min(1, (performance.now() - a.t0) / RESET_MS), e = 1 - Math.pow(1 - k, 3);
    if (k >= 1) { st.v2anim = null; return null; }
    const P = render2d.PAD, W = st.L.bounds.w * render2d.S + P * 2, H = st.L.bounds.h * render2d.S + P * 2;
    const to = render2d.viewBoxOf(st.L, st.autoZoom ? fr.view : null, W, H, P, aspect2d());
    const l = (u, v) => u + (v - u) * e;
    return { x: l(a.from.x, to.x), y: l(a.from.y, to.y), w: l(a.from.w, to.w), h: l(a.from.h, to.h) };
  }
  // the 2D box's proportions: a zoomed view fills it instead of keeping the whole scene's proportions
  function aspect2d() { const el = $('.ev-view2d'); const w = el.clientWidth - 20, h = el.clientHeight - 20; return w > 0 && h > 0 ? w / h : 0; }
  $('.ev-resetview').onclick = resetView;
  const v2 = $('.ev-view2d');
  const svgPoint = (svg, cx, cy) => { const p = svg.createSVGPoint(); p.x = cx; p.y = cy; return p.matrixTransform(svg.getScreenCTM().inverse()); };
  v2.addEventListener('wheel', (e) => {
    const svg = v2.querySelector('svg');
    if (!svg) return;
    e.preventDefault();
    const vb = svg.viewBox.baseVal, at = svgPoint(svg, e.clientX, e.clientY);
    const full = svg.dataset.w ? { w: +svg.dataset.w, h: +svg.dataset.h } : { w: vb.width, h: vb.height };
    const k = Math.exp(e.deltaY * 0.0015);
    const w = Math.min(full.w, Math.max(full.w / 12, vb.width * k)), h = w * vb.height / vb.width;
    const r = w / vb.width;
    st.view2d = { x: at.x - (at.x - vb.x) * r, y: at.y - (at.y - vb.y) * r, w, h };
    draw(0);
  }, { passive: false });
  let drag = null;
  v2.addEventListener('mousedown', (e) => { const svg = v2.querySelector('svg'); if (svg && e.button === 0) { const vb = svg.viewBox.baseVal; drag = { x: e.clientX, y: e.clientY, vb: { x: vb.x, y: vb.y, w: vb.width, h: vb.height }, k: vb.width / svg.getBoundingClientRect().width }; } });
  listen(global, 'mousemove', (e) => {
    if (!drag) return;
    const dx = (e.clientX - drag.x) * drag.k, dy = (e.clientY - drag.y) * drag.k;
    if (!st.view2d && Math.hypot(dx, dy) < 3) return;
    st.view2d = { ...drag.vb, x: drag.vb.x - dx, y: drag.vb.y - dy };
    draw(0);
  });
  listen(global, 'mouseup', () => { drag = null; });
  v2.addEventListener('dblclick', () => resetView());
  $('.ev-view3d').addEventListener('dblclick', () => resetView());
  // a click on the scene (not a drag that turns it): what it hit, for the host ("pick": a block, a link, a message,
  // with its name and where the run is) - the IDE gives it to the agent with what the user says at that moment
  let downAt = null;
  for (const el of [$('.ev-view3d'), $('.ev-view2d')]) {
    el.addEventListener('pointerdown', (e) => { downAt = { x: e.clientX, y: e.clientY }; });
    el.addEventListener('pointerup', (e) => {
      if (!downAt || Math.hypot(e.clientX - downAt.x, e.clientY - downAt.y) > 5 || !st.model || !st.lastFr) return;
      let hit = null;
      if (st.mode === '3d' && st.view3d) hit = st.view3d.pick(e.clientX, e.clientY);
      else if (st.mode === '2d') {
        const g = e.target.closest && e.target.closest('[data-msg],[data-link],[data-id]');
        if (g) hit = g.dataset.msg ? { kind: 'message', id: g.dataset.msg } : g.dataset.link ? { kind: 'link', id: g.dataset.link } : { kind: 'entity', id: g.dataset.id };
      }
      if (hit && st.mode === '3d' && st.view3d && st.view3d.glint && (hit.kind === 'actor' || hit.kind === 'object')) st.view3d.glint(hit.id, hit.frame);
      if (hit) emit('pick', pickInfo(hit, st.lastFr));
    });
  }
  // the pointer over the 3D scene: the block under it brightens (not while a button turns the scene)
  let hoverT = 0;
  $('.ev-view3d').addEventListener('pointermove', (e) => {
    if (e.buttons || st.mode !== '3d' || !st.view3d || !st.view3d.hover) return;
    if (hoverT) return;
    hoverT = requestAnimationFrame(() => { hoverT = 0; st.view3d.hover(e.clientX, e.clientY); });
  });
  $('.ev-view3d').addEventListener('pointerleave', () => { if (st.view3d && st.view3d.hover) st.view3d.hover(null); });
  function pickInfo(hit, fr) {
    const ent = (id) => fr.ents.find((x) => x.id === id);
    const nm = (id) => (ent(id) && ent(id).name) || id;
    const out = { kind: hit.kind, id: hit.id, scenario: st.model.meta.id || null, title: st.model.meta.title || null,
      step: fr.introText != null ? 0 : fr.caption, version: st.alt ? st.branch : null, view: st.mode, ...(hit.frame ? { frame: true } : {}) };
    if (hit.kind === 'message') {
      const m = fr.msgs.find((x) => x.id === hit.id) || {};
      Object.assign(out, { label: m.label, from: m.from, to: m.to, fromName: nm(m.from), toName: nm(m.to), status: m.status, response: m.rr === 'response' });
    } else if (hit.kind === 'link') {
      const l = fr.links.find((x) => x.id === hit.id) || {};
      Object.assign(out, { linkType: l.type, label: l.label || null, from: l.from, to: l.to, fromName: nm(l.from), toName: nm(l.to) });
    } else {
      const e = ent(hit.id) || {};
      Object.assign(out, { kind: e.kind === 'actor' ? 'actor' : 'object', name: e.name, entityType: e.type, state: e.state || null });
    }
    const step = fr.step || null;
    if (step && step.text) out.stepText = step.text;
    return out;
  }

  function changeSpeed(d) {
    const i = Math.max(0, Math.min(SPEEDS.length - 1, SPEEDS.indexOf(st.speed) + d));
    st.speed = SPEEDS[i]; speedSel.value = String(st.speed);
  }

  function readFile(f) {
    const r = new FileReader();
    r.onload = () => {
      let sc;
      try { sc = JSON.parse(r.result); } catch (err) { showErrors([`${f.name}: invalid JSON: ${err.message}`]); return; }
      scenarios.push(sc); fillList(); load(scenarios.length - 1);
    };
    r.readAsText(f);
  }

  function showErrors(errs) {
    const box = $('.ev-errors');
    box.hidden = !errs.length;
    box.innerHTML = errs.length ? '<b>' + esc(T.invalid) + '</b><ul>' + errs.slice(0, 30).map((e) => `<li>${esc(e)}</li>`).join('') + '</ul>' : '';
  }

  function load(i) {
    st.points = [];
    st.idx = i; sel.value = String(i);
    const res = dsl.compile(scenarios[i]);
    showErrors(res.errors);
    if (!res.model) { st.model = null; emit('error', { message: T.invalid, errors: res.errors }); return; }
    // alternatives: the runs share one cast and one layout; the story goes through them (chips, D: one run alone)
    st.alt = res.model.alt || null;
    st.diff = st.alt && st.alt.isDiff ? st.alt : null;
    st.Ls = st.alt ? Object.fromEntries(st.alt.runs.map((r) => [r, engine.layout(st.alt.models[r])])) : null;
    st.branch = st.alt ? 'baseline' : null; st.dvKey = null;
    st.model = st.alt ? st.alt.models.baseline : res.model; st.L = st.alt ? st.Ls.baseline : engine.layout(res.model);
    st.single = null;
    st.narr = O.narration || store.get('narration') || (st.alt ? dsl.narrationMode(st.alt) : 'inline');
    buildStory();
    st.pos = 0; st.ip = 0; st.sp = 0; st.say = null; st.playing = false; st.stopAt = null; resultsBack();
    $('.ev-scrub').max = String(total());
    const meta = st.model.meta;
    root.dataset.kind = st.diff ? 'diff' : meta.kind;
    root.dataset.alt = st.alt ? '1' : '';
    root.dataset.branch = st.alt ? st.branch : '';
    root.dataset.run = 'base';
    tintTo(st.branch, true);
    showRuns();
    $('.ev-diffview').hidden = !st.diff;
    applyCode();
    dv.setRun('now');
    attachSource(st.diff ? meta.id : null);
    if (st.view3d) st.view3d.resize();   // a change: the code panel takes the top of the stage
    const runs = st.alt ? st.alt.runs.map((r) => st.alt.models[r]) : [res.model];
    st.hbAny = runs.some((m) => m.hb && m.hb.events.length);
    st.hb = runs.some((m) => m.meta.kind === 'proof') ? 'on' : 'off';
    $('.ev-hbbtn').hidden = $('.ev-hb3dbtn').hidden = !runs.some((m) => m.hb && m.hb.edges.some((e) => e.type !== 'po'));
    $('.ev-title').innerHTML = `<span class="tid">${esc(meta.id)}</span> ${esc(meta.title)}`;
    $('.ev-initial').textContent = meta.initial || '';
    $('.ev-initial').hidden = !meta.initial;
    fillSteps(); st.lastFilled = st.branch;
    st.view2d = null; st.v2anim = null;
    if (st.view3d) st.view3d.setModel(st.model, st.L);
    if (st.viewTerm) st.viewTerm.setModel(st.model, st.L);
    if (O.hash) { try { history.replaceState(null, '', '#' + encodeURIComponent(meta.id ? `${meta.id}@${i}` : String(i))); } catch (e) { location.hash = encodeURIComponent(meta.id || String(i)); } }
    attachVoice(meta.id);
    lastStepKey = null;
    draw(0);
    emit('load', { scenario: meta.id || null, title: meta.title, kind: st.diff ? 'diff' : meta.kind, steps: st.model.steps.length, versions: st.alt ? st.alt.runs.slice() : null, alternatives: altList(), narration: narrState() });
  }

  // the step list: intro items, then the steps of the run shown. In a change every step says whether it is common to
  // both versions, changed (its variant in this run) or only in this run (purple: after the change, grey: now), and
  // which lines of code it runs (a click shows them)
  const refText = (c) => `${c.file.split('/').pop()}${c.side === 'after' ? '' : '@before'}${c.from ? ':' + c.from + (c.to > c.from ? '-' + c.to : '') : ''}`;
  // the step list: intro items, then the steps of the run on screen. With alternatives a step that differs between
  // the runs gets a chip per run that has it (in the run's colour, the one shown lit): a click shows that run's
  // variant of the step. A step this run does not have stays in its place, struck, without a number.
  const ALT_MARK = { common: '', changed: '≠', only: '+' };
  function runButtons(r, k) {
    if (!st.alt || r.kind === 'common') return '';
    // the runs that have this row; runs that share the baseline's variant are shown together with it
    const rs = st.alt.runs.filter((x) => r.runs[x] >= 0);
    return `<span class="alts">${rs.map((x) => `<button class="chip t-${st.alt.tags[x] || 'base'}${x === st.branch ? ' on' : ''}${x !== 'baseline' && r.same[x] ? ' same' : ''}" data-r="${esc(x)}" data-k="${r.runs[x]}" title="${esc(T.runT(st.alt.names[x], st.alt.kinds[x]))}"><i></i>${esc(st.alt.names[x])}</button>`).join('')}</span>`;
  }
  function fillSteps() {
    const m = st.model;
    const stepLi = m.steps.map((s, k) => {
      const r = st.alt ? st.alt.rows[s.row] : null;
      return `<li data-k="${k}" data-c="s${k + 1}" class="${s.result ? 'result' : ''}${s.events.some((e) => e.kind === 'violation') ? ' vio' : ''}${s.events.some((e) => e.kind === 'success') ? ' good' : ''}${st.alt && s.variant !== 'common' ? ' v-' + s.variant + ' t-' + (st.alt.tags[st.branch] || 'base') : ''}"><span class="n">${k + 1}</span>${st.alt && ALT_MARK[s.variant] ? `<span class="vk" title="${esc(s.variant === 'changed' ? T.variesT : T.onlyT)}">${ALT_MARK[s.variant]}</span>` : ''}${s.at ? `<span class="at">${esc(s.at)}</span>` : ''}${esc(s.text)}${r ? runButtons(r, k) : ''}${st.diff && s.code && s.code.length ? `<span class="code-ref">${s.code.map((c, j) => `<a data-k="${k}" data-j="${j}">${esc(refText(c))}</a>`).join(' · ')}</span>` : ''}</li>`;
    });
    let body = stepLi.join('');
    if (st.alt) {
      body = dsl.rowsOf(st.alt, st.branch).map((r) => {
        if (r.index >= 0) return stepLi[r.index];
        const other = st.alt.runs.find((x) => r.runs[x] >= 0);
        const s = other ? st.alt.models[other].steps[r.runs[other]] : null;
        return s ? `<li class="missing" data-other="${esc(other)}" data-k="${r.runs[other]}" title="${esc(T.missingT(st.alt.names[other]))}"><span class="n">·</span><span class="miss">${esc(T.missing(st.alt.names[st.branch], st.alt.names[other]))}</span><s>${esc(s.text)}</s>${runButtons(st.alt.rows[r.row], -1)}</li>` : '';
      }).join('');
    }
    $('.ev-steps').innerHTML = m.intro.map((it, k) =>
      `<li data-g="${k}" data-c="i${k}" class="intro"><span class="n">0.${k + 1}</span>${esc(it.text)}</li>`).join('') + body;
    $('.ev-steps').querySelectorAll('li').forEach((li) => (li.onclick = (e) => {
      const b = e.target.closest('button[data-r]');
      if (b) { e.stopPropagation(); setBranch(b.dataset.r, +b.dataset.k); return; }
      if (li.classList.contains('missing')) { setBranch(li.dataset.other, +li.dataset.k); return; }
      const a = e.target.closest('a[data-k]');
      if (a) { e.stopPropagation(); const c = st.model.steps[+a.dataset.k].code[+a.dataset.j]; dv.show([c], 'ref:' + Math.random()); return; }
      st.playing = false;
      if (li.dataset.g != null) seek(+li.dataset.g);
      else {
        // a step of the run on screen: its place in the story, or (a step the story does not tell) this run alone
        const k = +li.dataset.k, i = slotOf(st.branch, k);
        if (i >= 0) seek(M() + i); else setBranch(st.branch, k, true);
      }
      st.playing = true;
    }));
  }
  // the story: the scenario's narration in the mode picked (inline / sequential), or one run alone (st.single)
  function buildStory() {
    st.story = st.alt ? dsl.story(st.alt, st.single ? { run: st.single } : { mode: st.narr })
      : st.model ? st.model.steps.map((s, k) => ({ t: 'step', run: null, k })) : [];
  }
  // the run on screen changes (the story goes into an alternative, or the user picked one): the same scene, other marks
  function useRun(run) {
    if (!st.alt || run === st.branch) return;
    st.branch = run;
    st.model = st.alt.models[run]; st.L = st.Ls[run];
    root.dataset.branch = run;
    root.dataset.run = st.alt.tags[run] || 'base';
    tintTo(run);
    showRuns();
    $('.ev-title').innerHTML = `<span class="tid">${esc(st.model.meta.id)}</span> ${esc(st.model.meta.title)}`;
    dv.setRun(run === 'baseline' ? 'now' : 'after');
    st.dvKey = null;
    if (st.view3d) st.view3d.setModel(st.model, st.L, { keep: true });
    if (st.viewTerm) st.viewTerm.setModel(st.model, st.L, { keep: true });
    if (st.lastFilled !== run) { fillSteps(); st.lastFilled = run; }
    emit('alternative', { alternative: run, name: st.alt.names[run], kind: st.alt.kinds[run] });
    emit('version', { version: run });
  }
  // where we are in the run on screen: the step index (and the fraction of it), for moving to another story
  function here() {
    const { i, f } = slotAt(st.sp), s = st.story[i];
    if (!s || st.ip < M()) return { run: st.branch, k: -1, f: 0 };
    return s.t === 'say' ? { run: s.run, k: s.at, f: 0 } : { run: s.run, k: s.k, f };
  }
  // one run alone (a chip, D, a step's chip in the list): the same place in the common list of steps; a step that
  // run does not have: it goes to its next step (or, past the end, its last) and says so; to: that step of the run
  function setBranch(run, to, keepAt) {
    if (!st.alt || !st.alt.runs.includes(run)) return;
    const h = here(), mi = M();
    let k = 0, f = 0, note = '';
    if (to != null && to >= 0) k = to;
    else if (h.k >= 0 && h.run) {
      const from = st.alt.models[h.run].steps, into = st.alt.models[run].steps;
      const kk = Math.min(from.length - 1, h.k);
      const mp = dsl.mapStep(from, into, kk);
      if (mp && mp.exact) { k = mp.index; f = h.f; }
      else if (mp) {
        const row = from[kk].row, nx = into.findIndex((s) => s.row > row);
        k = nx >= 0 ? nx : into.length - 1;
        note = T.notIn(kk + 1, st.alt.names[h.run], st.alt.names[run], k + 1);
      }
    }
    const wasIntro = st.ip < mi && to == null;
    st.single = run;
    buildStory();
    if (st.voice) buildPlayers();
    $('.ev-scrub').max = String(total());
    stopAudio();
    useRun(run);
    setG(wasIntro ? G() : mi + Math.min(k + f, S()));
    showRuns();
    fillSteps(); st.lastFilled = run;
    draw(0);
    notice(note);
    emit('narration', narrState());
  }
  // the narration mode: inline (alternatives inside the baseline's story) or sequential; the user's choice wins over
  // the scenario's and is remembered
  function setNarration(mode) {
    if (!st.alt) return;
    mode = mode === 'sequential' ? 'sequential' : 'inline';
    const h = here();
    st.narr = mode; st.single = null;
    store.set('narration', mode);
    buildStory();
    if (st.voice) buildPlayers();
    $('.ev-scrub').max = String(total());
    stopAudio();
    let i = h.k >= 0 ? slotOf(h.run, h.k) : -1;
    if (i < 0 && h.k >= 0) { const row = st.alt.models[h.run].steps[Math.min(h.k, st.alt.models[h.run].steps.length - 1)].row; i = Math.max(0, st.story.findIndex((s) => s.row >= row)); }
    setG(st.ip < M() ? G() : M() + (i < 0 ? 0 : i + (h.k >= 0 ? h.f : 0)));
    showRuns();
    draw(0);
    emit('narration', narrState());
  }
  const narrState = () => (st.alt ? (st.single ? 'single:' + st.single : st.narr) : null);
  const altList = () => (st.alt ? st.alt.runs.map((r) => ({ id: r, name: st.alt.names[r], kind: st.alt.kinds[r], color: r === 'baseline' ? null : st.alt.tags[r] })) : null);
  // a short note over the scene (2.5 s)
  let noticeT = 0;
  function notice(text) {
    const el = $('.ev-notice');
    if (!el) return;
    clearTimeout(noticeT);
    el.textContent = text || ''; el.hidden = !text;
    if (text) noticeT = setTimeout(() => { el.hidden = true; }, 2500);
  }
  // ---- the code panel of a change (src/diffview.js): the source comes from scenarios/<ID>.src.js
  const dv = NS.diffview.create($('.ev-diffview'));
  const srcTried = {};
  function attachSource(id) {
    if (!id) { dv.setSource(null); return; }
    const have = (global.EXECVIZ_SRC || {})[id];
    if (have) { dv.setSource(have); return; }
    dv.setSource(null);
    dv.message(`loading the code of ${id}…`);
    if (srcTried[id]) { dv.message(`no code for ${id}: run node tools/srcfile.js ${id} (it writes scenarios/${id}.src.js from the scenario's "source")`); return; }
    srcTried[id] = true;
    const s = document.createElement('script');
    s.src = fresh(url(`scenarios/${encodeURIComponent(id)}.src.js`), Date.now().toString(36));
    s.onload = () => { if (st.model && st.model.meta.id === id) { dv.setSource((global.EXECVIZ_SRC || {})[id]); st.dvKey = null; draw(0); } };
    s.onerror = () => { s.remove(); dv.message(`no code for ${id}: run node tools/srcfile.js ${id} (it writes scenarios/${id}.src.js from the scenario's "source")`); };
    document.head.appendChild(s);
  }
  // a scenario tied to code: a diff (its own code panel, and the host's editor), or any scenario whose steps name
  // their code ("code", "transition"): the host's editor walks it as the panel would (code-panel=external)
  const codeWalk = () => !!(st.model && (st.diff || st.model.steps.some((x) => (x.code && x.code.length) || x.transition)));
  function drawCode(fr) {
    if (!codeWalk()) return;
    const step = fr.caption && fr.introText == null ? st.model.steps[fr.caption - 1] : null;
    const key = st.branch + ':' + (step ? fr.caption : 0);
    if (st.dvKey === key) return;
    const prev = st.dvKey;
    st.dvKey = key;
    // the transition into this step already played at the end of the previous one (while playing)
    if (st.transFired === key) { st.transFired = null; if (st.diff) dv.show(step ? step.code : [], key); return; }
    st.transFired = null;
    // one step forward (→, or play when the end of the step was missed): the previous step's transition leads here
    const m = /^([\w-]+):(\d+)$/.exec(prev || '');
    if (step && m && m[1] === String(st.branch) && +m[2] === fr.caption - 1 && fr.caption >= 2) {
      const from = st.model.steps[fr.caption - 2];
      if (from.transition) { runTransition(fr.caption - 1, key); return; }
    }
    if (st.diff) dv.show(step ? step.code : [], key);
    if (step) codeOut('step', fr.caption);
  }

  function resultsBack() { clearTimeout(st.resultsTimer); if (st.resultsGone) { st.resultsGone = false; st.redraw = Math.max(st.redraw || 0, 1); } }
  function toggle() {
    if (!st.model) return;
    resultsBack();
    if (G() >= total()) { setG(0); stopAudio(); }
    st.playing = !st.playing;
    // step mode: play only to the end of the current step (an intro item is a step too)
    st.stopAt = st.playing && st.stepMode ? Math.min(total(), Math.floor(G() + 1e-6) + 1) : null;
  }
  function stepBy(d) {
    if (!st.model) return;
    resultsBack();
    const was = st.playing;
    const g = G();
    const k = d > 0 ? Math.min(total(), Math.floor(g + 1e-6) + 1) : Math.max(0, Math.ceil(g - 1e-6) - 1);
    // playing: jump to the start of the next / previous step and go on playing;
    // paused: ▶▶ animates N -> N+1 and stops there, ◀◀ goes back one step
    if (d > 0 && !was) { stopAudio(); setG(k - 1); st.playing = true; st.stopAt = k; draw(0); }
    else if (d > 0) seek(k);
    else if (was) { const cur = Math.floor(g + 1e-6); seek(Math.max(0, g - cur < 0.15 ? cur - 1 : cur)); }   // like a player: restart this step, or the previous one if it just began
    else seek(k);
  }
  // p: position on the whole timeline (intro items first, then the steps)
  function seek(p, stop) { if (!st.model) return; resultsBack(); stopAudio(); if (st.transFired) { st.transFired = null; st.dvKey = null; } setG(p); if (stop) st.playing = false; st.stopAt = null; draw(0); }

  function setMode(m) {
    if (m === 'term' && !st.viewTerm) {
      if (!NS.renderterm) m = '3d';
      else {
        st.viewTerm = NS.renderterm.create($('.ev-viewterm'));
        st.viewTerm.onChange(() => { st.redraw = Math.max(st.redraw || 0, 2); });
        if (st.model) st.viewTerm.setModel(st.model, st.L);
      }
    }
    if (m === '3d' && !st.view3d) {
      if (!render3d || !render3d.available()) { $('.ev-mode').disabled = true; m = '2d'; }
      else {
        st.view3d = render3d.create($('.ev-view3d'), $('.ev-labels'));
        if (st.view3d.onChange) st.view3d.onChange(() => { st.redraw = Math.max(st.redraw || 0, 2); });
        st.view3d.resize();
        if (st.model) st.view3d.setModel(st.model, st.L);
      }
    }
    st.mode = m;
    root.dataset.mode = m;
    $('.ev-mode').textContent = m === '3d' ? '2D' : '3D';
    if (st.view3d) { st.view3d.setVisible(m === '3d'); st.view3d.resize(); }
    if (st.viewTerm) st.viewTerm.setVisible(m === 'term');
    draw(0);
  }

  function updatePanel(fr) {
    const n = fr.total;
    $('.ev-scrub').value = String(toBar(G()));
    const si = slotAt(st.sp).i, ss = st.story[si];
    // the time of the story, at 1× (with the voice-over: as long as it is spoken); the step is in the tooltip
    const tm = timeAt(), cEl = $('.ev-counter'), ct = `${mmss(tm[0])} / ${mmss(tm[1])}`;
    if (cEl.textContent !== ct) {
      cEl.textContent = ct;
      // the host shows how far the story is (and how long is left): once a second while it plays
      emit('time', { scenario: st.model ? st.model.meta.id || null : null, t: Math.round(tm[0]), total: Math.round(tm[1]), playing: st.playing,
        step: fr.introText != null ? 0 : fr.caption, steps: n });
    }
    cEl.title = T.stepOf(fr.introText != null ? `0.${fr.introK + 1} / ${S()}` : st.alt && !st.single ? `${st.sp >= S() ? S() : st.sp > 0 || (ss && ss.t === 'say') ? si + 1 : 0} / ${S()}` : `${fr.caption} / ${n}`);
    $('.ev-play').textContent = st.playing ? '❚❚' : '▶';
    const say = st.say && fr.introText == null ? st.say : null;
    const cap = fr.introText != null ? fr.introText : say ? say.text : fr.step ? fr.step.text : T.initialState;
    const capEl = $('.ev-caption');
    const runTag = st.alt && !say && fr.introText == null && st.branch !== 'baseline' ? `<span class="run t-${st.alt.tags[st.branch]}">${esc(st.alt.names[st.branch])}</span>` : '';
    const html = fr.introText != null ? `<span class="at">0.${fr.introK + 1}</span>${esc(cap)}` : say ? `<span class="run say t-${st.alt.tags[say.run] || 'base'}">${esc(st.alt.names[say.run])}</span>${esc(cap)}` : `${runTag}${fr.step && fr.step.at ? `<span class="at">${esc(fr.step.at)}</span>` : ''}${esc(cap)}`;
    if (capEl._h !== html) { capEl.innerHTML = html; capEl._h = html; capEl.classList.toggle('result', !!(fr.step && fr.step.result && !say)); capEl.classList.toggle('normal', st.model.meta.kind !== 'bug'); capEl.classList.toggle('say', !!say); }
    const wEl = $('.ev-what');
    const items = fr.introText == null && !st.say && fr.step && fr.step.desc ? fr.step.desc : [];
    let wh = items.length ? '<div class="wh">' + esc(T.what) + '</div><ul>' + items.map((x) => `<li>${esc(x)}</li>`).join('') + '</ul>' : '';
    // a change, at the end: what both runs have, but in a different state
    const chg = fr.ents.filter((e) => e.changed);
    if (chg.length && !st.say) wh += '<div class="wh chg">' + esc(T.nowAfter(st.model.changed.from, st.model.changed.to)) + '</div><ul class="chg">' + chg.map((e) => `<li><b>${esc(e.name)}</b>: <s>${esc(e.changed.before)}</s> → ${esc(e.changed.after)}</li>`).join('') + '</ul>';
    if (wEl._h !== wh) { wEl.innerHTML = wh; wEl._h = wh; wEl.hidden = !wh; }
    const vio = fr.violations;
    const vEl = $('.ev-violations');
    vEl.classList.toggle('gone', !!st.resultsGone);
    const vh = vio.map((v) => `<div class="v">⚠ ${esc(v.text)}</div>`).join('') + (fr.successes || []).map((v) => `<div class="s">✓ ${esc(v.text)}</div>`).join('');
    if (vEl._h !== vh) { vEl.innerHTML = vh; vEl._h = vh; }
    const notes = fr.notes.map((x) => `<div class="note">ℹ ${esc(x.text)}</div>`).join('');
    const nEl = $('.ev-notes');
    if (nEl._h !== notes) { nEl.innerHTML = notes; nEl._h = notes; }
    const cur = fr.introText != null ? 'i' + fr.introK : 's' + fr.caption;
    $('.ev-steps').querySelectorAll('li').forEach((li) => li.classList.toggle('cur', li.dataset.c === cur));
    // the list follows the story: the current step is kept in view (the list is how one moves between steps)
    const side = $('aside'), key = st.branch + ':' + cur;
    if (side._cur !== key) {
      side._cur = key;
      const li = $('.ev-steps li.cur');
      if (li && side.clientHeight) {
        const top = li.getBoundingClientRect().top - side.getBoundingClientRect().top + side.scrollTop;
        if (top < side.scrollTop + 40 || top + li.offsetHeight > side.scrollTop + side.clientHeight - 20) side.scrollTo({ top: Math.max(0, top - side.clientHeight * 0.3), behavior: st.playing ? 'smooth' : 'auto' });
      }
    }
  }

  function draw(dt) {
    if (!st.model) return;
    const fr = engine.frameAt(st.model, st.L, st.pos);
    const ik = introShown();
    if (ik >= 0) { const it = st.model.intro[ik]; fr.highlight = it.id; fr.introText = it.text; fr.introK = ik; }
    if (st.points && st.points.length) fr.points = st.points;
    if (!st.autoZoom || ik >= 0) { fr.view = null; fr.zoom = null; }   // the intro shows the whole scene
    drawHB(fr);
    drawCode(fr);
    const tn = tintNow(), bg = tn.slice(0, 3).map(Math.round);
    if (st.mode === '2d') $('.ev-view2d').innerHTML = render2d.renderSVG(st.model, st.L, fr, { zoom: st.autoZoom, viewBox: view2dFor(fr), aspect: aspect2d(), bg: st.alt ? `rgb(${bg.map((v) => v + 6).join(',')})` : null });
    else if (st.mode === 'term') { if (st.viewTerm) { st.viewTerm.setBackground(st.alt ? bg : null); st.viewTerm.render(fr, dt); } }
    else if (st.view3d) { st.view3d.setBackground(bg, tn.slice(3)); st.view3d.render(fr, dt); }
    // the ⤢ button shows while the view was moved by hand
    root.classList.toggle('moved', st.mode === '2d' ? !!st.view2d : st.mode === 'term' ? !!(st.viewTerm && st.viewTerm.isMoved()) : !!(st.view3d && st.view3d.isMoved()));
    updatePanel(fr);
    st.lastFr = fr;
    after(fr);
    return fr;
  }

  function tick(now) {
    const dt = st.last ? Math.min(0.1, (now - st.last) / 1000) : 0;
    st.last = now;
    // hold the clock while a step's voice is starting (at most 1.5 s, in case the audio never starts)
    if (st.voiceWait && now - st.voiceWait > 1500) st.voiceWait = 0;
    if (st.model && st.playing && !st.voiceWait && inIntro()) {
      // an intro item: an even pace, its length set by its voice
      const k = Math.floor(st.ip + 1e-9), len = introLen(k);
      const t = (st.ip - k) * len + dt;
      st.ip = t >= len ? k + 1 : k + t / len;
      if (st.stopAt != null && G() >= st.stopAt) { setG(st.stopAt); st.playing = false; st.stopAt = null; }
    } else if (st.model && st.playing && !st.voiceWait) {
      const n = S();
      const i = Math.min(n - 1, Math.floor(st.sp + 1e-9));
      const len = stepLen(i);
      const t = slotT(st.sp - i, i, len) + dt;
      st.sp = t >= len ? i + 1 : i + slotU(t, i, len);
      applySlot();
      // a change: at the end of a step its transition plays (the call blinks, the code view moves to the next step),
      // when the story goes on with the next step of the same run
      const s = st.story[i], nx = st.story[i + 1];
      if (codeWalk() && st.sp < i + 1 && s && s.t === 'step' && nx && nx.t === 'step' && nx.run === s.run && nx.k === s.k + 1 && len - t <= TRANSITION_LEAD / st.speed) {
        const k = s.k, step = st.model.steps[k], nextKey = st.branch + ':' + (k + 2);
        if (step.transition && st.transFired !== nextKey && st.dvKey === st.branch + ':' + (k + 1)) {
          st.transFired = nextKey;
          runTransition(k + 1, nextKey);
        }
      }
      if (st.stopAt != null && G() >= st.stopAt) { setG(st.stopAt); st.playing = false; st.stopAt = null; }
      if (st.sp >= n) {
        st.sp = n; applySlot(); st.playing = false; emit('ended', { scenario: st.model.meta.id || null, version: st.alt ? st.branch : null });
        // the results (violations, claims) after the run has played to its end: a few seconds, then they go, not to
        // cover the scene; any move (a seek, a step, play) brings them back
        clearTimeout(st.resultsTimer);
        st.resultsTimer = setTimeout(() => { st.resultsGone = true; st.redraw = Math.max(st.redraw || 0, 1); }, 4000);
      }
    }
    syncVoice();
    // a still scene is not drawn again: only while playing, while something moves (the view flying back, the
    // background changing colour) and for a couple of frames after a change (the camera moved by hand, a resize)
    // a pause (by the user, at a stop point, at the end) is a change too: the ▶ button and the time must show it
    if (st.playing !== st.wasPlaying) { st.wasPlaying = st.playing; st.redraw = Math.max(st.redraw || 0, 1); }
    if (st.playing || st.v2anim || tinting() || st.redraw > 0 || (st.mode === '3d' && st.view3d && st.view3d.busy()) || (st.mode === 'term' && st.viewTerm && st.viewTerm.busy())) {
      draw(dt);
      if (st.redraw > 0) st.redraw--;
    }
    if (!destroyed && !global.__execvizManual) rafId = requestAnimationFrame(tick);
  }


  // ---- the player's size: the layout follows the root element, not the window (a panel, an iframe, a webview)
  function fit() {
    const w = root.clientWidth, h = root.clientHeight;
    const size = embed.sizeClass(w, h);
    if (root.dataset.size !== size) root.dataset.size = size;
    if (st.view3d) st.view3d.resize();
    if (st.mode === '2d') draw(0);
  }
  let ro = null;
  if (typeof ResizeObserver === 'function') { ro = new ResizeObserver(() => fit()); ro.observe(root); ro.observe($('.ev-stage')); }
  else listen(global, 'resize', fit);

  // ---- panels the host can switch off: the step list, the header, the controls, the code panel, HB
  function togglePanels(p) {
    p = p || {};
    const flag = (name, v) => { if (v != null) root.dataset[name] = v ? '1' : '0'; };
    flag('steps', p.steps); flag('header', p.header); flag('controls', p.controls);
    if (p.code != null) setCodeOn(!!p.code);
    if (p.hb != null && st.hbAny) { st.hb = p.hb ? 'on' : 'off'; draw(0); }
    if (p.codePanel) root.dataset.codepanel = p.codePanel;
    fit();
    return panels();
  }
  const panels = () => ({ steps: root.dataset.steps === '1' || (root.dataset.steps !== '0' && !/small/.test(root.dataset.size || '')), header: root.dataset.header !== '0', controls: root.dataset.controls !== '0', code: !!st.codeOn, hb: hbShown(), codePanel: root.dataset.codepanel });

  // ---- events for the host: step, play, pause, ended, version, load, error, code
  let lastStepKey = null, lastPlaying = false;
  function after(fr) {
    const key = st.idx + ':' + (st.alt ? st.branch : '') + ':' + (fr.introText != null ? 'i' + fr.introK : st.say ? 'say:' + st.say.key : fr.caption);
    if (key !== lastStepKey) {
      lastStepKey = key;
      emit('step', { scenario: st.model.meta.id || null, step: fr.introText != null ? 0 : fr.caption, intro: fr.introText != null ? fr.introK + 1 : 0, total: fr.total, version: st.alt ? st.branch : null, alternative: st.alt ? st.branch : null, slot: slotAt(st.sp).i + 1, slots: S(), say: !!st.say, text: fr.introText != null ? fr.introText : st.say ? st.say.text : fr.step ? fr.step.text : '' });
    }
    if (st.playing !== lastPlaying) { lastPlaying = st.playing; emit(st.playing ? 'play' : 'pause', { step: fr.caption }); }
  }
  // the code of a change for an editor host: the step's lines, then on a transition the call and the next step's lines
  function codeOut(phase, k) {
    if (!codeWalk()) return;
    const steps = st.model.steps, id = st.model.meta.id;
    const shown = phase === 'transition-go' ? steps[k] : steps[k - 1];
    if (shown && shown.code && shown.code[0]) st.codeFile = shown.code[0].file;
    emit('code', strip(embed.codeEvent({ phase, k, step: steps[k - 1], next: steps[k], version: st.branch, id, src: (global.EXECVIZ_SRC || {})[id],
      source: st.diff ? st.diff.source : st.model.meta.source, diff: !!st.diff })));
  }
  const strip = (m) => { const o = Object.assign({}, m); delete o.type; return o; };
  let goT = 0;
  function runTransition(k, key) {   // k: the step (1-based) whose transition leads to step k + 1
    const s = st.model.steps;
    clearTimeout(goT);
    const o = transOpts(), was = st.diff ? dv.file : st.codeFile, to = (s[k].code || [])[0];
    if (st.diff) dv.transition(s[k - 1].transition, s[k].code, key, o);
    codeOut('transition-blink', k);
    // the editor moves on when the panel does: after the blink, and in another file after the ring and the tab blink
    const other = to && was && String(was).split('/').pop() !== String(to.file).split('/').pop();
    goT = setTimeout(() => codeOut('transition-go', k), o.blink + (other ? o.ring + o.tab : 0));
  }

  // ---- loading: an index in the list, a scenario id, a scenario object, a URL of a JSON file
  function loadAny(x) {
    if (x == null) return Promise.resolve(false);
    if (typeof x === 'number') { if (!scenarios[x]) return Promise.resolve(false); load(x); return Promise.resolve(!!st.model); }
    if (typeof x === 'object') { scenarios.push(x); fillList(); load(scenarios.length - 1); return Promise.resolve(!!st.model); }
    const s = String(x);
    const at = s.split('@'), byIdx = at[1] != null ? +at[1] : NaN;
    let i = !isNaN(byIdx) && scenarios[byIdx] && (!at[0] || scenarios[byIdx].id === at[0]) ? byIdx : scenarios.findIndex((c) => c.id === at[0]);
    if (i >= 0) { load(i); return Promise.resolve(!!st.model); }
    if (/\.json($|\?)|^https?:|^\.{0,2}\//.test(s)) {
      return fetch(new URL(s, BASE || location.href).href).then((r) => { if (!r.ok) throw new Error(`${s}: HTTP ${r.status}`); return r.json(); })
        .then((sc) => loadAny(sc))
        .catch((err) => { showErrors([String(err.message || err)]); emit('error', { message: String(err.message || err) }); return false; });
    }
    // an id: its file in the data folder (scenarios/<ID>.json)
    if (/^[A-Za-z0-9_.-]+$/.test(at[0]) && at[1] == null) return loadAny(`scenarios/${encodeURIComponent(at[0])}.json`);
    showErrors([`no scenario "${s}"`]); emit('error', { message: `no scenario "${s}"` });
    return Promise.resolve(false);
  }

  function getFile(file, side) {
    const id = st.model && st.model.meta.id, src = (global.EXECVIZ_SRC || {})[id];
    const f = src && src.files ? src.files.find((x) => x.path === embed.resolvePath(src, file)) : null;
    if (!f) return null;
    const sd = side === 'after' ? 'after' : 'before';
    return { file: f.path, side: sd, text: f[sd], status: f.status || null };
  }
  function gotoCode(file, line, side) {
    if (!st.model) return 0;
    const src = (global.EXECVIZ_SRC || {})[st.model.meta.id];
    const k = embed.stepAtCode(st.model.steps, src, file, line, side);
    if (k) seekStep(k);
    return k;
  }
  // step k (1-based) of the run on screen, as it stands when it is done (play goes on after it); 0: the very beginning
  function seekStep(k) {
    if (!st.model) return;
    k = Math.max(0, Math.min(st.model.steps.length, Math.round(k) || 0));
    if (k === 0) { seek(0); return; }
    const i = slotOf(st.alt ? st.branch : null, k - 1);
    if (i >= 0) seek(M() + i + 1); else setBranch(st.branch, k - 1);
  }
  function getState() {
    const fr = st.lastFr;
    return {
      scenario: st.model ? st.model.meta.id || null : null, title: st.model ? st.model.meta.title : null,
      step: fr ? (fr.introText != null ? 0 : fr.caption) : 0, total: st.model ? st.model.steps.length : 0,
      version: st.alt ? st.branch : null, versions: st.alt ? st.alt.runs.slice() : null, alternative: st.alt ? st.branch : null, alternatives: altList(), narration: narrState(), slot: slotAt(st.sp).i + 1, slots: S(), mode: st.mode, playing: st.playing,
      speed: st.speed, voice: !!(st.voice && st.voiceOn), panels: panels(), theme: root.dataset.theme, time: timeAt().map(Math.round),
      scenarios: scenarios.map((s) => s.id || null)
    };
  }

  let destroyed = false, rafId = 0;
  const api = {
    root,
    load: (x) => loadAny(x),
    play: () => { if (st.model && !st.playing) toggle(); },
    pause: () => { if (st.playing) toggle(); },
    toggle: () => toggle(),
    next: () => stepBy(1),
    prev: () => stepBy(-1),
    seek: (k) => seekStep(k),
    point: (ids, step) => {
      if (step != null && st.model) seekStep(+step);
      st.points = (ids || []).map(String).filter(Boolean);
      st.redraw = Math.max(st.redraw || 0, 2);
      const known = st.model ? st.points.filter((id) => st.model.decl[id]) : [];
      return { pointed: known, unknown: st.points.filter((id) => !known.includes(id)) };
    },
    setVersion: (v) => { setBranch(v === 'now' ? 'baseline' : v); return st.branch; },
    setAlternative: (v) => { setBranch(v === 'now' ? 'baseline' : v); return st.branch; },
    setNarration: (m) => { setNarration(m); return narrState(); },
    setMode: (m) => { setMode(m === '2d' || m === 'term' ? m : '3d'); return st.mode; },
    setSpeed: (v) => { st.speed = SPEEDS.reduce((a, b) => (Math.abs(b - v) < Math.abs(a - v) ? b : a)); speedSel.value = String(st.speed); return st.speed; },
    setVoice: (on) => { setVoiceOn(on); return st.voiceOn; },
    setStepMode: (on) => setStepMode(on),
    setTheme: (th) => { root.dataset.theme = th === 'light' ? 'light' : 'dark'; return root.dataset.theme; },
    togglePanels,
    getState,
    getFile,
    gotoCode,
    on: (ev, cb) => { (subs[ev] = subs[ev] || []).push(cb); return () => api.off(ev, cb); },
    off: (ev, cb) => { subs[ev] = (subs[ev] || []).filter((f) => f !== cb); },
    destroy: () => {
      destroyed = true; cancelAnimationFrame(rafId); clearTimeout(goT); stopAudio();
      for (const a of allAudio) { a.pause(); a.removeAttribute('src'); }
      offs.forEach((f) => f()); offs.length = 0;
      if (ro) ro.disconnect();
      if (st.view3d && st.view3d.renderer) st.view3d.renderer.dispose();
      if (st.viewTerm) st.viewTerm.dispose();
      root.remove();
    },
    // internals, for screenshots, tests and debugging
    _: { st, get dv() { return dv; }, renderAt: (p) => { st.playing = false; setG(M() + p); return draw(0.016); }, setNarration, buildStory, renderAtG: (g) => { st.playing = false; setG(g); return draw(0.016); }, seekG: (g) => seek(g), setBranch, setAutoZoom, setCodeOn, resetView, introLen, stepLen, toBar, get audio() { return curPlayer() || new Audio(); }, scenarios }
  };

  // ---- postMessage from the host (the parent page of an iframe, an editor's webview)
  if (O.messages) {
    listen(global, 'message', (e) => {
      if (e.source && e.source !== global.parent && e.source !== global) return;   // only the frame that holds the player
      const msg = e.data;
      let r;
      try { r = embed.handleMessage(api, msg); } catch (err) { post(embed.eventMessage('reply', { to: msg && msg.type, id: msg && msg.id, error: String(err.message || err) })); return; }
      if (!r.handled) return;
      Promise.resolve(r.reply).then((result) => {
        if (result === undefined && (msg.id == null)) return;
        post(embed.eventMessage('reply', { to: msg.type, id: msg.id == null ? null : msg.id, result: result === undefined ? null : result }));
      }, (err) => post(embed.eventMessage('reply', { to: msg.type, id: msg.id, error: String(err.message || err) })));
    });
  }

  // ---- start: the options, then the scenario (options.scenario, or #ID on a page of its own, or the first)
  setVoiceOn(O.voice != null ? O.voice : store.get('voice') !== '0');
  setStepMode(O.step != null ? O.step : store.get('stepMode') === '1');
  if (O.speed !== 1) api.setSpeed(O.speed);
  togglePanels({ steps: O.steps, header: O.header, controls: O.controls });
  setMode(O.mode === '2d' || O.mode === 'term' ? O.mode : '3d');
  fit();
  const first = O.scenario != null ? O.scenario : O.hash && location.hash.length > 1 ? decodeURIComponent(location.hash.slice(1)) : (scenarios.length ? 0 : null);
  const ready = (first == null ? Promise.resolve(false) : loadAny(first)).then((ok) => {
    if (!ok && first != null && typeof first !== 'number' && scenarios.length && !st.model) loadAny(0);
    if (!scenarios.length) showErrors([T.none]);
    if (st.model && st.alt && O.version) { const v = O.version === 'now' ? 'baseline' : O.version; if (st.alt.runs.includes(v) && v !== 'baseline') setBranch(v); }
    if (O.hb != null) togglePanels({ hb: O.hb });
    if (st.model && O.autoplay) api.play();
    emit('ready', getState());
    return api;
  });
  api.ready = ready;
  rafId = requestAnimationFrame(tick);
  return api;
  }

  NS.mount = mount;
})(typeof self !== 'undefined' ? self : this);
