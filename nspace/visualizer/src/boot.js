/* A page that is only the player (index.html; also an iframe or an editor's webview): mount it on #execviz-app with
 * the options of the element's data-* attributes and the URL (?mode=2d&autoplay=1&scenario=ID …).
 * Inside a frame it listens to postMessage from the parent and tells it what happens (execviz.* messages). */
(function (global) {
  'use strict';
  const NS = global.ExecViz;
  const el = document.getElementById('execviz-app');
  if (!el || !NS || !NS.mount) return;
  const framed = global.parent && global.parent !== global;
  // VS Code webview: the only way to talk to the extension (acquireVsCodeApi may be called once per page)
  const vscode = typeof global.acquireVsCodeApi === 'function' ? global.acquireVsCodeApi() : null;
  const given = {};
  if (framed || vscode) { given.messages = true; if (!('keyboard' in el.dataset)) given.keyboard = 'global'; }
  if (vscode) { given.post = (m) => vscode.postMessage(m); given.hash = false; }
  // ?voice=NAME was the second take of the voice-over before; keep it working
  const q = new URLSearchParams(location.search);
  if (q.has('voice') && !/^(0|1|true|false|on|off|yes|no)?$/i.test(q.get('voice'))) given.voiceVariant = q.get('voice');
  if (q.get('debug') === 'audio') given.debugAudio = true;   // ?debug=audio: log every voice clip decision
  const opts = NS.embed.parseOptions(location.search, el.dataset, given);   // a take name in ?voice= is not a boolean: skipped there
  if (framed && !('hash' in el.dataset) && !q.has('hash')) opts.hash = false;
  // the scenarios: scenarios.bundle.js, loaded here with the load time in its URL, so a rebuilt bundle is never
  // taken from the browser's cache (a page that included it itself already has it)
  const start = () => { NS.app = NS.mount(el, opts); };
  if (global.EXECVIZ_SCENARIOS || el.dataset.bundle === '0') start();
  else {
    const s = document.createElement('script');
    s.src = 'scenarios.bundle.js?v=' + Date.now().toString(36);
    s.onload = start; s.onerror = start;
    document.head.appendChild(s);
  }
})(typeof self !== 'undefined' ? self : this);
