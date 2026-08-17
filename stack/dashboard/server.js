#!/usr/bin/env node
/**
 * Starlight Status Dashboard — zero-dependency Node http server.
 * Serves the single-page dashboard on :4300 and exposes /api/status JSON.
 * No npm deps; uses only node:http, node:fs, node:path, node:url and child_process.
 */


const http = require('http');
const fs = require('fs');
const path = require('path');
const { execSync } = require('child_process');

const PORT = 4300;
const ROOT = __dirname;
const VAULT = process.env.HOME + '/Documents/Starlight Memories';

const SERVICES = [
  'understory',
  'pithagoras',
  'starlight-ui',
  'omniroute',
  'moonlight-tts',
  // guardian is a self-healing mechanism: active timer = guardian armed
];
const GUARD_UNIT = 'moonlight-guardian.timer';
const PORTS = [3800, 4100, 4200, 9880, 20128, 4300];

function sh(cmd) {
  try {
    // '-e' keeps stderr silent so playerctl/nvidia noise never leaks into the response
    return execSync(cmd, { timeout: 5000, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch (e) {
    return '';
  }
}

function serviceActive(name) {
  const unit = name + '.service';
  const st = sh(`systemctl --user is-active ${unit}`);
  return { unit, state: st || 'unknown', active: st === 'active' };
}

function guardActive() {
  const st = sh(`systemctl --user is-active ${GUARD_UNIT}`);
  return { unit: GUARD_UNIT, state: st || 'unknown', active: st === 'active' };
}

function portListening(port) {
  // Match a listing like ":3800 " on the local line.
  const out = sh(`ss -ltn`);
  return out.split('\n').some((l) => l.includes(':' + port + ' '));
}

function gpuInfo() {
  const line = sh(`nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits`);
  if (!line) return { free: null, total: null, used: null, available: false };
  const [used, total] = line.split(',').map((s) => parseInt(s.trim(), 10) || 0);
  return { free: total - used, total, used, available: true };
}

function spotifyInfo() {
  const status = sh(`playerctl status`);
  // graceful off: no player, or a player that is stopped/paused with nothing to show
  const meta = status ? sh(`playerctl metadata --format '{{title}} - {{artist}}'`) : '';
  if (!status || !meta || status.trim().toLowerCase() === 'stopped') {
    return { status: 'off', track: null };
  }
  return { status: status.toLowerCase(), track: meta || null };
}

function vaultInfo() {
  const commit = sh(`cd "${VAULT}" && git log -1 --format='%h'`);
  const dirty = sh(`cd "${VAULT}" && git status --porcelain ${''} 2>/dev/null | wc -l`);
  const uncommitted = parseInt(dirty, 10) || 0;
  return { commit: commit || 'n/a', uncommitted };
}

function briefing() {
  try {
    const dir = path.join(VAULT, 'logs', 'briefings');
    const files = fs.readdirSync(dir).filter((f) => f.endsWith('.md'));
    if (!files.length) return [];
    files.sort();
    const newest = path.join(dir, files[files.length - 1]);
    const raw = fs.readFileSync(newest, 'utf8');
    // Strip YAML frontmatter block if present
    const body = raw.replace(/^---[\s\S]*?---\s*/, '');
    const lines = body.split('\n').map((l) => l.trim()).filter(Boolean).slice(0, 3);
    return lines;
  } catch (e) {
    return [];
  }
}

function buildStatus() {
  const services = {};
  for (const s of SERVICES) services[s] = serviceActive(s);
  services.guardian = guardActive();

  const ports = {};
  for (const p of PORTS) ports[String(p)] = portListening(p);

  const gpu = gpuInfo();
  const spotify = spotifyInfo();
  const vault = vaultInfo();

  // Health: all primary services + all external ports up (ignore own :4300 for "down" but report it)
  const serviceDown = Object.values(services).some((s) => !s.active);
  const portsDown = [3800, 4100, 4200, 9880, 20128].some((p) => !ports[p]);
  const gpuHealthy = gpu.available && gpu.free > 256;
  const opHealthy = !serviceDown && !portsDown && gpuHealthy;

  return {
    service: 'starlight-dashboard',
    ts: new Date().toISOString(),
    healthy: opHealthy,
    services,
    ports,
    gpu,
    spotify,
    vault,
    briefing: briefing(),
    port: PORT,
  };
}

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'application/javascript',
  '.css': 'text/css',
  '.json': 'application/json',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
};

const server = http.createServer((req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  if (url.pathname === '/api/status') {
    res.writeHead(200, {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
    });
    res.end(JSON.stringify(buildStatus()));
    return;
  }
  if (url.pathname === '/' || url.pathname === '/index.html') {
    serve(req, res, path.join(ROOT, 'index.html'));
    return;
  }
  // allow sprites + any static file within dashboard dir
  if (url.pathname.startsWith('/img/')) {
    serve(req, res, path.join(ROOT, url.pathname));
    return;
  }
  res.writeHead(404, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify({ error: 'not found' }));
});

function serve(_req, res, full) {
  const ext = path.extname(full).toLowerCase();
  fs.readFile(full, (err, data) => {
    if (err) {
      res.writeHead(404, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ error: 'not found' }));
      return;
    }
    res.writeHead(200, { 'Content-Type': MIME[ext] || 'application/octet-stream', 'Cache-Control': 'no-cache' });
    res.end(data);
  });
}

server.listen(PORT, '0.0.0.0', () => {
  console.log(`Starlight dashboard listening on http://0.0.0.0:${PORT}`);
});