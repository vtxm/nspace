// HTTP + SSE client for the nspace service (Node built-ins only).
'use strict';
const http = require('http');
const https = require('https');

class Client {
  constructor(url, token) { this.url = url.replace(/\/$/, ''); this.token = token || ''; this.stopped = false; this.req = null; }

  request(method, path, body) {
    const u = new URL(this.url + path);
    const lib = u.protocol === 'https:' ? https : http;
    const data = body === undefined ? null : Buffer.from(JSON.stringify(body));
    const headers = { 'Content-Type': 'application/json' };
    if (this.token) headers.Authorization = `Bearer ${this.token}`;
    if (data) headers['Content-Length'] = data.length;
    return new Promise((resolve, reject) => {
      const req = lib.request(u, { method, headers, timeout: 15000 }, (res) => {
        const chunks = [];
        res.on('data', (c) => chunks.push(c));
        res.on('end', () => {
          const text = Buffer.concat(chunks).toString('utf8');
          let j = text;
          try { j = JSON.parse(text); } catch (e) { /* not JSON */ }
          if (res.statusCode >= 400) reject(new Error((j && j.error) || `${res.statusCode} ${text.slice(0, 200)}`));
          else resolve(j);
        });
      });
      req.on('timeout', () => req.destroy(new Error('timeout')));
      req.on('error', reject);
      if (data) req.write(data);
      req.end();
    });
  }
  get(p) { return this.request('GET', p); }
  post(p, b) { return this.request('POST', p, b === undefined ? {} : b); }

  // Server-sent events with resume (Last-Event-ID) and reconnect.
  events(query, onEvent, onState) {
    let last = 0;
    const connect = () => {
      if (this.stopped) return;
      const u = new URL(`${this.url}/api/events?${query}`);
      const lib = u.protocol === 'https:' ? https : http;
      const headers = { Accept: 'text/event-stream' };
      if (this.token) headers.Authorization = `Bearer ${this.token}`;
      if (last) headers['Last-Event-ID'] = String(last);
      this.req = lib.get(u, { headers }, (res) => {
        if (res.statusCode !== 200) { res.resume(); onState && onState(false); setTimeout(connect, 3000); return; }
        onState && onState(true);
        let buf = '';
        res.setEncoding('utf8');
        res.on('data', (chunk) => {
          buf += chunk;
          let i;
          while ((i = buf.indexOf('\n\n')) >= 0) {
            const block = buf.slice(0, i); buf = buf.slice(i + 2);
            let id = null; const data = [];
            for (const line of block.split('\n')) {
              if (line.startsWith('id:')) id = line.slice(3).trim();
              else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
            }
            if (!data.length) continue;
            if (id && +id > 0) last = +id;
            try { onEvent(JSON.parse(data.join('\n'))); } catch (e) { console.error('nspace event', e); }
          }
        });
        res.on('end', () => { onState && onState(false); setTimeout(connect, 2000); });
        res.on('error', () => {});
      });
      this.req.on('error', () => { onState && onState(false); setTimeout(connect, 3000); });
    };
    connect();
  }
  stop() { this.stopped = true; if (this.req) this.req.destroy(); }
}
module.exports = { Client };
