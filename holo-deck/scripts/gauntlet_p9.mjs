#!/usr/bin/env node
// P9a gauntlet: capture REAL engine SSE for 9s idle + probe GET endpoints,
// then diff the real event vocabulary against what the store actually handles.
// Read-only against the engine — no POST/PUT/DELETE/PATCH anywhere.
import http from 'node:http';
import { readFileSync } from 'node:fs';

const get = (path) => new Promise((res) => {
  http.get({ host: '127.0.0.1', port: 8771, path }, r => {
    let b = ''; r.on('data', c => b += c);
    r.on('end', () => res({ code: r.statusCode, body: b }));
  }).on('error', e => res({ code: 0, body: String(e) }));
});

// ── 1. capture 9s of idle SSE ──
const events = new Map();
await new Promise(done => {
  const req = http.get({ host: '127.0.0.1', port: 8771, path: '/events' }, res => {
    let buf = '';
    res.on('data', c => {
      buf += c;
      let i;
      while ((i = buf.indexOf('\n\n')) >= 0) {
        const frame = buf.slice(0, i); buf = buf.slice(i + 2);
        // engine SSE frames carry no `event:` line — the real name is in the
        // JSON body's `event` key (mirror of the store's onmessage parser).
        const data = frame.match(/^data: (.+)$/m)?.[1] || '';
        let ev = frame.match(/^event: (.+)$/m)?.[1] || '';
        if (!ev) { try { ev = String(JSON.parse(data)?.event ?? 'message'); } catch { ev = 'message'; } }
        if (!events.has(ev)) events.set(ev, data.slice(0, 240));
      }
    });
    res.on('end', done); res.on('error', done);
  });
  req.on('error', done);
  setTimeout(() => { req.destroy(); done(); }, 9000);
});
console.log('── real idle SSE vocabulary (' + events.size + ' distinct):');
for (const [k, v] of events) console.log('  ' + k.padEnd(22) + '→ ' + v);

// ── 2. probe GET endpoints ──
console.log('── GET endpoints:');
for (const ep of ['/health', '/capabilities', '/resources', '/timeline', '/debug/wake']) {
  const r = await get(ep);
  console.log('  ' + ep.padEnd(14) + r.code + '  ' + (r.body || '').slice(0, 160));
}

// ── 3. diff against store.ts handled events ──
// P9a normalization: the store strips underscores + lowercases every event
// name before the switch — mirror that here so the diff is truthful.
const norm = (x) => String(x).toLowerCase().replace(/_/g, "");
const store = readFileSync(new URL('../src/store.ts', import.meta.url), 'utf8');
const handled = new Set();
const re = /case\s+"([a-z_]+)":/g;
let m;
while ((m = re.exec(store))) handled.add(m[1]);
// store also has two non-switch ingest paths (post-switch if-blocks)
for (const extra of ['avatarstate', 'voiceloopcomplete']) handled.add(extra);
console.log('── store.ts handles ' + handled.size + ' case events:');
console.log('  ' + [...handled].join(', '));
const real = [...events.keys()].map(norm);
const unhandled = real.filter(e => !handled.has(e));
const handledButSilent = [...handled].filter(e => !real.includes(e));
console.log('── verdict:');
console.log('  real-but-unhandled (idle): ' + (unhandled.join(', ') || '(none — full coverage of idle vocabulary)'));
console.log('  handled-but-not-idle (fire on wake/act): ' + (handledButSilent.join(', ') || '(none)'));
const caps = await get('/capabilities');
const capEvents = [];
try { const j = JSON.parse(caps.body || '{}'); if (Array.isArray(j.events)) capEvents.push(...j.events); } catch {}
const missing = capEvents.map(norm).filter(e => !handled.has(e));
console.log('  capabilities-declared but store-unhandled: ' + (missing.join(', ') || '(none — full coverage)'));
