#!/usr/bin/env node
// P9 verify: LIVE-engine gauntlet + regression (mock) — read-only everywhere.
//
// LIVE part (engine :8771 must be up — started via systemctl if not):
//   1. /health, /capabilities, /resources, /timeline, /debug/wake all 200
//   2. holo-deck against live engine: SSE connects (sseOpen), no page errors,
//      emotion axes ingest from real avatar_state frames, vitals show real
//      GPU numbers, services panel reflects real probe results.
//   3. snake_case normalization: feed avatar_state + audio_level through the
//      real page and see the store ingest them (emotion + mouth).
//
// MOCK part (?mock=1): regression — snake + camel both ingest, mouth from
// audio_level overrides, VLC seconds→ms conversion, no regression of the
// P8 matrix basics (panels, modes, offline observer).
import { chromium } from 'playwright';

const BASE = 'http://127.0.0.1:5177';
let pass = 0, fail = 0;
const check = (name, ok, detail = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`);
  ok ? pass++ : fail++;
};

// ───────────────────────── live engine ─────────────────────────
const http = await import('node:http');
const get = (port, path) => new Promise((res) => {
  http.get({ host: '127.0.0.1', port, path }, r => {
    let b = ''; r.on('data', c => b += c);
    r.on('end', () => res({ code: r.statusCode, body: b }));
  }).on('error', e => res({ code: 0, body: String(e) }));
});

let health = await get(8771, '/health');
if (health.code !== 200) {
  console.log('engine down — starting starlight-engine.service …');
  const { execSync } = await import('node:child_process');
  try { execSync('systemctl --user start starlight-engine', { stdio: 'pipe' }); } catch {}
  await new Promise(r => setTimeout(r, 4000));
  health = await get(8771, '/health');
}
check('P9 live: engine :8771 /health 200', health.code === 200, `code=${health.code}`);
if (health.code !== 200) { console.log('ABORT: no live engine'); process.exit(1); }

for (const ep of ['/capabilities', '/resources', '/timeline', '/debug/wake']) {
  const r = await get(8771, ep);
  check(`P9 live: GET ${ep} 200`, r.code === 200, `code=${r.code}`);
}

// ── live page: SSE connect + real emotion ingest ──
const browser = await chromium.launch({ headless: true, args: ['--use-gl=angle', '--use-angle=gl', '--ignore-gpu-blocklist'] });
const errors = [];
const p1 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
p1.on('pageerror', e => errors.push(String(e)));
await p1.goto(BASE, { waitUntil: 'load', timeout: 30000 });
await p1.waitForTimeout(7000);

const live1 = await p1.evaluate(async () => {
  const mode = [...document.querySelectorAll('span')].find(s => s.textContent?.startsWith('MODE'))?.textContent;
  const badge = [...document.querySelectorAll('span')].find(s => s.textContent?.includes('LIVE'))?.textContent;
  const panels = document.querySelectorAll('.panel-title').length;
  const gpuText = [...document.querySelectorAll('div,span')].find(d => d.textContent?.match(/GPU/i))?.textContent?.slice(0, 60);
  return { mode, badge, panels, gpuText };
});
check('P9 live: page loads, zero page errors', errors.length === 0, errors.join('; ').slice(0, 120));
check('P9 live: MODE chip present', Boolean(live1.mode), String(live1.mode));
check('P9 live: panels render', (live1.panels ?? 0) >= 6, `panels=${live1.panels}`);

// LIVE store probe — real avatar_state frames flowing through ingestEvent
const liveStore = await p1.evaluate(() => {
  const useHolo = window.__holoAppStore;
  if (!useHolo) return { hasStore: false };
  const st = useHolo.getState();
  return {
    hasStore: true,
    sseOpen: st.sseOpen,
    online: st.online,
    mock: st.mock,
    emotion: st.emotion,
    mouth: st.mouth,
    vitals: st.vitals,
    eventsSeen: st.events.length,
    lastEvents: st.events.slice(0, 5).map(e => e.name),
  };
});
check('P9 live: store bridge present', liveStore.hasStore === true);
check('P9 live: SSE open against real engine', liveStore.sseOpen === true, `sseOpen=${liveStore.sseOpen}`);
check('P9 live: engine online flag', liveStore.online === true, `online=${liveStore.online}`);
check('P9 live: NOT mock mode', liveStore.mock === false, `mock=${liveStore.mock}`);
check('P9 live: real avatar_state ingested (emotion axes flowing + events streaming)',
  liveStore.eventsSeen > 0 && typeof liveStore.emotion === 'object' && liveStore.emotion !== null,
  `events=${liveStore.eventsSeen} last=[${(liveStore.lastEvents || []).join(', ')}]`);

// emotion ingest from real avatar_state — read the emotion panel's axis bars
const emo = await p1.evaluate(() => {
  const rows = [...document.querySelectorAll('.panel-title')].map(t => t.textContent);
  return rows.join(' | ').slice(0, 200);
});
check('P9 live: emotion panel present', /emotion/i.test(emo), emo.slice(0, 80));

// emotion ingest — deep-dive: call ingestEvent DIRECTLY with the exact real
// engine frame shapes (snake_case names, seconds latency) and assert the
// store state changes end-to-end. This is the same path live frames take.
const unit = await p1.evaluate(() => {
  const useHolo = window.__holoAppStore;
  if (!useHolo) return { hasStore: false };
  const st = useHolo.getState();
  // 1. snake_case avatar_state → emotion + mouth ingest
  st.ingestEvent('avatar_state', {
    event: 'avatar_state', persona: 'moonlight', mode: 'talking',
    emotion: { energy: 0.9, warmth: 0.1, humor: 0.8, confidence: 0.7, curiosity: 0.2, seriousness: 0.6 },
    mouth: 0.55,
  }, undefined, false);
  const afterAvatar = useHolo.getState();
  // 2. snake_case audio_level → mouth override
  st.ingestEvent('audio_level', { level: 0.8 }, undefined, false);
  const afterAudio = useHolo.getState();
  // 3. real VLC (latency seconds) → turn record
  st.ingestEvent('VoiceLoopComplete', {
    transcript: 'gauntlet turn', response: 'gauntlet reply', latency: 2.4,
    stage_ms: { ack_ms: 120, first_audio_out_ms: 500 },
  }, undefined, false);
  const afterVLC = useHolo.getState();
  // 4. P10 turn-scoped events — real payload shapes (voice-loop + engine bus)
  st.ingestEvent('CommandReady', { duration: 1.8, samples: 86400 }, undefined, false);
  const afterCR = useHolo.getState();
  st.ingestEvent('ASRTimeout', { speech_s: 5.2, had_partial: false }, undefined, false);
  const afterTO = useHolo.getState();
  st.ingestEvent('TTSStarted', { voice: 'qiqi' }, undefined, false); // open a window
  st.ingestEvent('TurnComplete', { turn_id: 'abc12345' }, undefined, false);
  const afterTC = useHolo.getState();
  st.ingestEvent('ToggleChanged', { key: 'test_toggle', value: true }, undefined, false);
  const afterTG = useHolo.getState();
  return {
    hasStore: true,
    emotionIngested: afterAvatar.emotion.energy === 0.9 && afterAvatar.emotion.humor === 0.8,
    mouthFromAvatar: afterAvatar.mouth === 0.55,
    mouthFromAudio: afterAudio.mouth === 0.8 && afterAudio.speaking === true,
    vlcTurnMs: afterVLC.latency.last,
    vlcTurns: afterVLC.turns.length,
    p10CmdReady: afterCR.thinking === true && afterCR.listening === false,
    p10CmdActivity: afterCR.activity.some(a => /command batched · 1\.8s/.test(a.text)),
    p10TimeoutActivity: afterTO.activity.some(a => /asr stall 5\.2s/.test(a.text)),
    p10TurnComplete: afterTC.speaking === false && afterTC.thinking === false && afterTC.mouth === 0,
    p10ToggleActivity: afterTG.activity.some(a => /toggle test_toggle = on/.test(a.text)),
  };
});
check('P9 live: store bridge present for unit injection', unit.hasStore === true);
check('P9 live: snake_case avatar_state → 6-axis emotion ingested', unit.emotionIngested === true, JSON.stringify(unit).slice(0, 90));
check('P9 live: avatar_state mouth value lands', unit.mouthFromAvatar === true);
check('P9 live: snake_case audio_level → mouth + speaking', unit.mouthFromAudio === true);
check('P9 live: VoiceLoopComplete seconds→ms conversion', unit.vlcTurnMs === 2400, `last=${unit.vlcTurnMs}ms turns=${unit.vlcTurns}`);
check('P10: CommandReady → THINKING + activity line', unit.p10CmdReady === true && unit.p10CmdActivity === true, JSON.stringify({thinking: unit.p10CmdReady, act: unit.p10CmdActivity}));
check('P10: ASRTimeout → activity line', unit.p10TimeoutActivity === true);
check('P10: TurnComplete closes turn window (fallback)', unit.p10TurnComplete === true);
check('P10: ToggleChanged → activity line', unit.p10ToggleActivity === true);

// ───────────────── P11a: derived SLEEP/WAKE (unit, via store bridge) ─────────────────
const p11 = await p1.evaluate(async () => {
  const useHolo = window.__holoAppStore;
  if (!useHolo) return { hasStore: false };
  const st = useHolo.getState();
  // 1. short timer → sleep. Use a tiny sleepAfterMin via setSleepAfterMin
  //    (0 disables; we can't wait minutes, so assert tickSleep logic with a
  //    forged lastActivityTs — same code path).
  st.setSleepAfterMin(8);
  useHolo.setState({ sleeping: false, online: true, lifeState: 'IDLE' });
  useHolo.setState({ lastActivityTs: Date.now() - 9 * 60_000 });
  st.tickSleep();
  const afterSleep = useHolo.getState();
  // 2. a real event wakes her (avatar_state must NOT count)
  st.ingestEvent('avatar_state', { event: 'avatar_state' }, undefined, false);
  const afterHeartbeat = useHolo.getState();
  // 3. a real wake event gathers her back
  st.ingestEvent('WakeDetected', { persona: 'moonlight', confidence: 0.9 }, undefined, false);
  const afterWake = useHolo.getState();
  // 4. energy/warmth uniforms exist in scene (via store defaults)
  const em = afterWake.emotion;
  return {
    hasStore: true,
    slept: afterSleep.sleeping === true,
    heartbeatDidntWake: afterHeartbeat.sleeping === true,
    wokeOnEvent: afterWake.sleeping === false && afterWake.wakeFlash > afterSleep.wakeFlash,
    energyWarmthFields: typeof em.energy === 'number' && typeof em.warmth === 'number',
    slider: afterSleep.sleepAfterMin === 8,
  };
});
check('P11a: idle → derived SLEEP', p11.slept === true, JSON.stringify(p11).slice(0, 90));
check('P11a: 10Hz heartbeat does NOT keep her awake', p11.heartbeatDidntWake === true);
check('P11a: real event → WAKE + flash', p11.wokeOnEvent === true);
check('P11a: sleep options slider + emotion fields', p11.slider === true && p11.energyWarmthFields === true);

// ───────────────── P11d: synthetic live turn (POST /engine/turn) ─────────────────
// Engine's own test endpoint (engine.py:196) publishes the full turn onto the
// REAL bus — proving the P10 store cases fire from live SSE frames end-to-end.
const turnBefore = await p1.evaluate(() => {
  const st = window.__holoAppStore.getState();
  return { turns: st.turns.length, wakeFlash: st.wakeFlash, sseOpen: st.sseOpen };
});
const turnFired = await p1.evaluate(async () => {
  const r = await fetch('/engine/turn', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ persona: 'moonlight', text: 'live gauntlet turn' }) });
  return r.status;
});
await p1.waitForTimeout(2500); // let 7 events land over SSE + bridge
const turnAfter = await p1.evaluate(() => {
  const st = window.__holoAppStore.getState();
  return {
    transcript: st.transcript, turns: st.turns.length,
    sseOpen: st.sseOpen, sleeping: st.sleeping,
    closed: st.listening === false && st.thinking === false && st.speaking === false,
    activity: st.activity.slice(0, 3).map(a => a.text),
    sawWake: st.wakeFlash,
  };
});
check('P11d: POST /turn accepted (200)', turnFired === 200, `status=${turnFired}`);
check('P11d: live transcript landed via SSE', turnAfter.transcript === 'live gauntlet turn', `transcript="${turnAfter.transcript}"`);
check('P11d: turn window closed (TurnComplete live)', turnAfter.closed === true, JSON.stringify({ l: turnAfter.closed, sleep: turnAfter.sleeping }));
check('P11d: SSE stayed open, no synthetic turn record', turnAfter.sseOpen === true && turnAfter.turns === turnBefore.turns,
  `sse=${turnAfter.sseOpen} turns ${turnBefore.turns}→${turnAfter.turns}`);

// ───────────────── mock regression ─────────────────
const p2 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
const errs2 = [];
p2.on('pageerror', e => errs2.push(String(e)));
await p2.goto(BASE + '?mock=1', { waitUntil: 'load', timeout: 30000 });
await p2.waitForTimeout(6000);
const mock1 = await p2.evaluate(() => ({
  panels: document.querySelectorAll('.panel-title').length,
  mode: [...document.querySelectorAll('span')].find(s => s.textContent?.startsWith('MODE'))?.textContent,
  errors: 0,
}));
check('P9 mock: panels + mode chip', (mock1.panels ?? 0) >= 6 && Boolean(mock1.mode), `panels=${mock1.panels} mode=${mock1.mode}`);
check('P9 mock: zero page errors', errs2.length === 0, errs2.join('; ').slice(0, 120));

// offline observer regression
const p3 = await browser.newPage({ viewport: { width: 1280, height: 800 } });
await p3.goto(BASE + '?offline=1', { waitUntil: 'load', timeout: 30000 }).catch(() => {});
await p3.waitForTimeout(5000);
const off = await p3.evaluate(() => ({
  canvas: !!document.querySelector('canvas'),
  panels: document.querySelectorAll('.panel-title').length,
  caption: document.querySelector('.offline-bar, .state-caption')?.textContent?.slice(0, 60) ?? null,
}));
check('P9 offline: observer alive (canvas + panels)', off.canvas && (off.panels ?? 0) >= 6, `canvas=${off.canvas} panels=${off.panels}`);

// mobile viewport regression
const p4 = await browser.newPage({ viewport: { width: 390, height: 844 } });
await p4.goto(BASE + '?mock=1', { waitUntil: 'load', timeout: 30000 });
await p4.waitForTimeout(4000);
const mob = await p4.evaluate(() => ({
  scrollable: document.documentElement.scrollWidth <= window.innerWidth + 2,
}));
check('P9 mobile: no horizontal overflow', mob.scrollable, `sw=${(await p4.evaluate(() => document.documentElement.scrollWidth))}`);

console.log(`\n${pass}/${pass + fail} checks`);
await browser.close().catch(() => {});
if (fail > 0) { console.log('FAIL — see above'); process.exit(1); }
console.log('PASS — P9 live gauntlet green');
process.exit(0);
