/* execviz embedding: the pure parts of ExecViz.mount (no DOM): options from a URL / data-attributes, the
 * postMessage protocol (messages in, events out) and the code-navigation payload for an editor host.
 * Loaded in the browser as window.ExecViz.embed and in Node (tests) as a CommonJS module. */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else (root.ExecViz = root.ExecViz || {}).embed = api;
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  const PREFIX = 'execviz.';
  const BOOL = ['autoplay', 'voice', 'step', 'header', 'controls', 'steps', 'code', 'hb', 'hash', 'messages', 'storage'];
  const ENUM = {
    mode: ['2d', '3d', 'term'], narration: ['inline', 'sequential'], theme: ['dark', 'light'], lang: ['en', 'ru'],
    keyboard: ['global', 'focus', 'off'], codePanel: ['internal', 'external', 'both']
  };
  const STR = ['scenario', 'base', 'audioBase', 'voiceVariant', 'targetOrigin', 'version'];
  // URL / data-attribute spelling -> option name (data-code-panel arrives as dataset.codePanel)
  const ALIAS = { codepanel: 'codePanel', 'code-panel': 'codePanel', audiobase: 'audioBase', alternative: 'version', alt: 'version', run: 'version', 'audio-base': 'audioBase', s: 'scenario', id: 'scenario', variant: 'voiceVariant', targetorigin: 'targetOrigin' };
  const DEFAULTS = {
    scenario: null, mode: '3d', version: null, narration: null, autoplay: false, voice: null, step: null, speed: 1,
    header: true, controls: true, steps: null, code: true, hb: null, theme: 'dark', lang: 'en',
    keyboard: 'focus', hash: false, messages: false, storage: true, codePanel: 'internal',
    base: null, audioBase: null, voiceVariant: '', targetOrigin: '*'
  };

  function bool(v) {
    if (typeof v === 'boolean') return v;
    const s = String(v).trim().toLowerCase();
    if (s === '' || s === '1' || s === 'true' || s === 'yes' || s === 'on') return true;
    if (s === '0' || s === 'false' || s === 'no' || s === 'off') return false;
    return null;
  }

  /** One option from text (a URL parameter or a data-attribute). Returns [name, value] or null when unknown / bad. */
  function option(key, raw) {
    const name = ALIAS[key] || ALIAS[key.toLowerCase()] || key;
    if (BOOL.includes(name)) { const b = bool(raw); return b == null ? null : [name, b]; }
    if (ENUM[name]) { const v = String(raw).trim().toLowerCase(); return ENUM[name].includes(v) ? [name, v] : null; }
    if (name === 'speed') { const v = parseFloat(raw); return v > 0 && v <= 8 ? [name, v] : null; }
    if (STR.includes(name)) return [name, String(raw)];
    return null;
  }

  /**
   * Options from a query string ("?mode=2d&autoplay=1"), an element's dataset ({mode: '2d'}) and an object given in
   * code, in that order of strength: code > dataset > URL. Unknown keys and bad values are skipped (listed in .ignored).
   */
  function parseOptions(search, dataset, given) {
    const out = Object.assign({}, DEFAULTS), ignored = [];
    const take = (k, v) => { const o = option(k, v); if (o) out[o[0]] = o[1]; else ignored.push(k); };
    if (search) {
      const q = String(search).replace(/^[?#]/, '');
      for (const part of q.split('&')) {
        if (!part) continue;
        const i = part.indexOf('=');
        const k = decodeURIComponent(i < 0 ? part : part.slice(0, i)), v = i < 0 ? '' : decodeURIComponent(part.slice(i + 1).replace(/\+/g, ' '));
        take(k, v);
      }
    }
    if (dataset) for (const k of Object.keys(dataset)) take(k, dataset[k]);
    if (given) for (const k of Object.keys(given)) { if (given[k] !== undefined) out[k] = given[k]; }
    Object.defineProperty(out, 'ignored', { value: ignored, enumerable: false });
    return out;
  }

  // ---- postMessage: {type: 'execviz.<command>', ...} in; {type: 'execviz.<event>', ...} out
  const COMMANDS = {
    load: (p, m) => p.load(m.scenario != null ? m.scenario : m.url != null ? m.url : m.id),
    play: (p) => p.play(),
    pause: (p) => p.pause(),
    toggle: (p) => p.toggle(),
    seek: (p, m) => p.seek(+m.step),
    next: (p) => p.next(),
    prev: (p) => p.prev(),
    setVersion: (p, m) => p.setAlternative(m.version != null ? m.version : m.alternative),
    setAlternative: (p, m) => p.setAlternative(m.alternative != null ? m.alternative : m.version),
    setNarration: (p, m) => p.setNarration(m.narration || m.mode),
    setMode: (p, m) => p.setMode(m.mode),
    setSpeed: (p, m) => p.setSpeed(+m.speed),
    setVoice: (p, m) => p.setVoice(m.on !== false),
    setTheme: (p, m) => p.setTheme(m.theme),
    panels: (p, m) => p.togglePanels(m.panels || m),
    getState: (p) => p.getState(),
    getFile: (p, m) => p.getFile(m.file, m.side),
    gotoCode: (p, m) => p.gotoCode(m.file, +m.line, m.side),
    // the host (an agent explaining) points at parts of the scene: rings around them until the next point ([]: none)
    point: (p, m) => p.point(m.ids || (m.id ? [m.id] : []), m.step)
  };

  /**
   * Run one incoming message on a player. Returns {handled, reply?}: reply is what the command answered (a value or a
   * promise), sent back to the host as {type: 'execviz.reply', to: <type>, id, result | error}.
   */
  function handleMessage(player, msg) {
    if (!msg || typeof msg !== 'object' || typeof msg.type !== 'string' || msg.type.indexOf(PREFIX) !== 0) return { handled: false };
    const cmd = COMMANDS[msg.type.slice(PREFIX.length)];
    if (!cmd) return { handled: false };
    return { handled: true, reply: cmd(player, msg) };
  }

  /** An event for the host: {type: 'execviz.<name>', ...payload}. */
  function eventMessage(name, payload) { return Object.assign({ type: PREFIX + name }, payload || {}); }

  // ---- code navigation for an editor host: where the step's code is and what to highlight
  /** The full path of a file named in a scenario (a path or just its name) among the change's files. */
  function resolvePath(src, name) {
    if (!src || !Array.isArray(src.files) || !name) return name || null;
    const f = src.files.find((x) => x.path === name) || src.files.find((x) => x.path.endsWith('/' + name));
    return f ? f.path : name;
  }
  function fileOf(src, name) {
    if (!src || !Array.isArray(src.files)) return null;
    const p = resolvePath(src, name);
    return src.files.find((x) => x.path === p) || null;
  }
  /** The text of one line (1-based) of a file of the change, on one side ('before' | 'after'). */
  function lineText(src, name, side, line) {
    const f = fileOf(src, name), text = f ? f[side === 'after' ? 'after' : 'before'] : null;
    if (typeof text !== 'string') return null;
    const lines = text.split('\n');
    return line >= 1 && line <= lines.length ? lines[line - 1].replace(/\r$/, '') : null;
  }
  const sideOf = (s) => (s === 'after' ? 'after' : 'before');

  /**
   * The payload of an 'execviz.code' event.
   * step: the compiled step (its code refs {file, side, from, to}; its transition {file, side, line, text}), k: its
   * 1-based number; phase: 'step' (the step's code), 'transition-blink' (the call that leads to the next step) or
   * 'transition-go' (the next step's code, at the end of the transition); src: window.EXECVIZ_SRC[id] (file texts),
   * source: the scenario's "source" (repo / root, base, head, pr).
   */
  function codeEvent(opts) {
    const { step, k, phase, version, id, src, source, next, diff } = opts;
    const refsOf = (s) => (s && s.code ? s.code : []).map((c) => ({
      file: resolvePath(src, c.file), name: c.file, side: sideOf(c.side),
      lines: [c.from || 1, c.to || c.from || 1]
    }));
    const target = phase === 'transition-go' ? next : step;
    const refs = refsOf(target);
    const highlights = [];
    const tr = step && step.transition;
    if (tr && phase !== 'step') {
      const lt = lineText(src, tr.file, sideOf(tr.side), tr.line);
      const start = lt == null || !tr.text ? -1 : lt.indexOf(tr.text);
      highlights.push({ file: resolvePath(src, tr.file), name: tr.file, side: sideOf(tr.side), line: tr.line, text: tr.text, start: start < 0 ? null : start, end: start < 0 ? null : start + tr.text.length, kind: tr.text ? 'call' : 'line' });
    }
    // focus: the call while it blinks, else the step's first range
    const focus = phase === 'transition-blink' && highlights.length
      ? { file: highlights[0].file, side: highlights[0].side, line: highlights[0].line }
      : refs.length ? { file: refs[0].file, side: refs[0].side, line: refs[0].lines[0] } : null;
    const s = source || {};
    // not a diff: the files as they are, no sides
    if (diff === false) for (const x of [...refs, ...highlights, ...(focus ? [focus] : [])]) x.side = null;
    return eventMessage('code', {
      scenario: id || null, version: version || null, phase, step: phase === 'transition-go' ? k + 1 : k, diff: diff !== false,
      refs, highlights, focus, next: phase === 'transition-blink' ? refsOf(next) : undefined,
      select: phase !== 'transition-blink' && target && target.select ? Object.assign({}, target.select, { file: resolvePath(src, target.select.file), name: target.select.file }) : undefined,
      source: { mode: s.mode || (src && src.mode) || null, repo: s.repo || null, root: s.root || null, patch: s.patch || null,
        base: s.base || (src && src.base) || null, head: s.head || (src && src.head) || null, pr: s.pr || (src && src.pr) || null, github: s.github || null }
    });
  }

  /** The step (1-based) whose code covers a line of a file, in a run's steps; 0 when none. */
  function stepAtCode(steps, src, file, line, side) {
    const want = resolvePath(src, file);
    let best = 0, span = Infinity;
    (steps || []).forEach((s, i) => (s.code || []).forEach((c) => {
      if (resolvePath(src, c.file) !== want && !(want || '').endsWith('/' + c.file)) return;
      if (side && sideOf(c.side) !== sideOf(side)) return;
      const a = c.from || 1, b = c.to || a;
      if (line >= a && line <= b && b - a < span) { best = i + 1; span = b - a; }
    }));
    return best;
  }

  // ---- UI strings
  const STRINGS = {
    en: {
      scenario: 'Scenario', open: 'Open…', openT: 'Open a scenario JSON (or drop it on the page)', modeT: 'Switch 2D / 3D (M)', termT: 'Terminal view: the 3D scene as a terminal shows it, in pixels or braille characters (T)',
      svgT: 'Save the 2D animation as one SVG file (no sound): opens in any browser, can be attached to a ticket',
      runsT: 'The runs: the baseline and its alternatives; the lit one is on screen, a click shows that run alone (D)', runT: (n, k) => `${n} (${k}): show this run`,
      narrT: 'How the alternatives are told (N): inline, inside the baseline story; or sequential, one whole run after the other', narrInline: 'inline', narrSeq: 'sequential',
      variesT: 'this step differs between the runs', onlyT: 'only in this run', resetT: 'Back to the default view (C, double click)',
      play: 'Play / pause (Space; ← → steps, Home / End)', stepOf: (s) => `step ${s}`,
      voice: 'voice', voiceT: 'Voice-over (V)', code: 'code', codeT: 'Code panel: the diff of the change, the lines of the step lit (K)',
      hbT: 'Happens-before panel: the run so far as lanes of actors and arrows; the paths that prove the claims in green (H)',
      hb3dT: 'Happens-before graph in the 3D scene: time goes up from every actor (G)', step: 'step',
      stepT: 'Step mode: play stops at the end of every step, before its details fade (S)', speed: 'speed', speedT: 'Speed (+/−)',
      legendOk: 'ok', legendGood: 'done / success', legendProgress: 'in progress', legendWarn: 'waiting / suspect', legendBad: 'failure / violation',
      initialState: 'initial state', what: 'What happens in this step', nowAfter: (a, b) => `${a} → ${b}`,
      invalid: 'Scenario is not valid', none: 'No scenario: open one (?scenario=ID) or drop a JSON file here.',
      notIn: (k, a, b, n) => `step ${k} of ${a} is not in ${b}: ${b} stands at its step ${n}, the nearest one`,
      missing: (a, b) => `not in ${a} · only in ${b}`, missingT: (b) => `not in this run: only in ${b} (click to open it there)`,
      dvsplitT: 'Drag to resize the code panel', hbsplitT: 'Drag to resize the happens-before panel'
    },
    ru: {
      scenario: 'Сценарий', open: 'Открыть…', openT: 'Открыть JSON сценария (или перетащить его на страницу)', modeT: 'Переключить 2D / 3D (M)', termT: 'Терминал: 3D-сцена, как её показывает терминал, пикселями или Брайлем (T)',
      svgT: 'Сохранить 2D-анимацию одним SVG-файлом (без звука): открывается в любом браузере, можно приложить к тикету',
      runsT: 'Прогоны: baseline и альтернативы; горит тот, что на экране, щелчок покажет только его (D)', runT: (n, k) => `${n} (${k}): показать этот прогон`,
      narrT: 'Как рассказывать альтернативы (N): по блокам, внутри рассказа baseline; или последовательно, один прогон целиком, потом другой', narrInline: 'по блокам', narrSeq: 'последовательно',
      variesT: 'этот шаг отличается в прогонах', onlyT: 'есть только в этом прогоне', resetT: 'Вернуть вид по умолчанию (C, двойной щелчок)',
      play: 'Пуск / пауза (пробел; ← → по шагам, Home / End)', stepOf: (s) => `шаг ${s}`,
      voice: 'голос', voiceT: 'Озвучка (V)', code: 'код', codeT: 'Панель кода: дифф изменения, строки шага подсвечены (K)',
      hbT: 'Панель happens-before: ход прогона дорожками акторов и стрелками; пути, доказывающие утверждения, зелёные (H)',
      hb3dT: 'Граф happens-before в 3D-сцене: время идёт вверх от каждого актора (G)', step: 'шаг',
      stepT: 'Пошаговый режим: воспроизведение останавливается в конце каждого шага (S)', speed: 'скорость', speedT: 'Скорость (+/−)',
      legendOk: 'норма', legendGood: 'готово / успех', legendProgress: 'в процессе', legendWarn: 'ожидание / подозрение', legendBad: 'сбой / нарушение',
      initialState: 'начальное состояние', what: 'Что происходит на этом шаге', nowAfter: (a, b) => `${a} → ${b}`,
      invalid: 'Сценарий с ошибками', none: 'Нет сценария: откройте его (?scenario=ID) или перетащите сюда JSON.',
      notIn: (k, a, b, n) => `шага ${k} прогона «${a}» нет в «${b}»: показан его шаг ${n}, ближайший`,
      missing: (a, b) => `нет в «${a}» · только в «${b}»`, missingT: (b) => `нет в этом прогоне: только в «${b}» (щелчок откроет его там)`,
      dvsplitT: 'Потяните, чтобы изменить высоту панели кода', hbsplitT: 'Потяните, чтобы изменить высоту панели happens-before'
    }
  };
  const strings = (lang) => STRINGS[lang] || STRINGS.en;

  /** data-size of the root from its size: narrow (steps under the scene), small (compact bars), tiny. */
  function sizeClass(w, h) {
    const out = [];
    if (w < 900) out.push('narrow');
    if (w < 700 || h < 480) out.push('small');
    if (w < 460 || h < 300) out.push('tiny');
    return out.join(' ');
  }

  return { DEFAULTS, parseOptions, option, handleMessage, eventMessage, codeEvent, stepAtCode, resolvePath, lineText, strings, sizeClass, PREFIX };
});
