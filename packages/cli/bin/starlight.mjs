#!/usr/bin/env node
/**
 * Starlight Engine CLI — one command for the whole Moonlight OS.
 *
 *   npm i -g @starlight/cli     (from the repo: npm i -g ./packages/cli)
 *   starlight up                # engine + HUD together
 *   starlight hud               # HUD only (dev server :5199)
 *   starlight cockpit           # terminal cockpit (ASCII/WAVE/HOLO/CONSTRUCT)
 *   starlight status|health|... # anything else passes through to the Python switchboard
 *
 * Zero npm dependencies — stdlib only, like the rest of the engine.
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..", ".."); // repo root (packages/cli/bin/../../..)
// tui4/cockpit/staros need textual — the moonlight venv has it; plain
// python3 doesn't (v1 curses days are over). STARLIGHT_PYTHON overrides.
const VENV_PY = "/opt/starlight-venvs/moonlight-v2/bin/python";
const PY = process.env.STARLIGHT_PYTHON
  || (existsSync(VENV_PY) ? VENV_PY : "python3");

const CYAN = "\x1b[36m", DIM = "\x1b[2m", RST = "\x1b[0m", MAG = "\x1b[35m";

function banner() {
  console.log(`${MAG}🌙 STARLIGHT ENGINE${RST} ${DIM}— Moonlight OS${RST}`);
}

function py(args, opts = {}) {
  return spawn(PY, args, { cwd: ROOT, stdio: "inherit", ...opts });
}

function run(cmd, args, opts = {}) {
  return new Promise((res) => {
    const p = spawn(cmd, args, { cwd: ROOT, stdio: "inherit", ...opts });
    p.on("exit", (code) => res(code ?? 1));
    p.on("error", (e) => { console.error(`${cmd}: ${e.message}`); res(127); });
  });
}

async function probe(url, timeoutMs = 1500) {
  try {
    const c = new AbortController();
    const t = setTimeout(() => c.abort(), timeoutMs);
    const r = await fetch(url, { signal: c.signal });
    clearTimeout(t);
    return r.ok || r.status < 500; // any HTTP answer = something is listening
  } catch { return false; }
}

async function up() {
  banner();
  const children = [];
  let shuttingDown = false;
  const shutdown = () => {
    if (shuttingDown) return;
    shuttingDown = true;
    console.log(`\n${DIM}shutting down…${RST}`);
    for (const c of children) { try { c.kill("SIGTERM"); } catch {} }
    setTimeout(() => process.exit(0), 800);
  };
  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);

  // 1. Engine core (:8771) — start only if nothing is listening already
  if (await probe("http://127.0.0.1:8771/health")) {
    console.log(`${CYAN}▸ engine${RST}  ${DIM}already running on :8771 — reusing${RST}`);
  } else {
    console.log(`${CYAN}▸ engine${RST}  ${DIM}python3 main.py engine${RST}`);
    children.push(py(["main.py", "engine"]));
  }

  // 2. Voice loop (:8760) — usually a systemd service; report, don't spawn
  if (await probe("http://127.0.0.1:8760/health")) {
    console.log(`${CYAN}▸ voice${RST}   ${DIM}loop running on :8760${RST}`);
  } else {
    console.log(`${CYAN}▸ voice${RST}   ${DIM}loop offline — start with: starlight start starlight-voice${RST}`);
  }

  // 3. HUD — prefer built dist + static server, fall back to vite dev
  const dist = join(ROOT, "packages", "hud", "dist", "index.html");
  if (await probe("http://127.0.0.1:5174/")) {
    console.log(`${CYAN}▸ hud${RST}     ${DIM}already serving on :5174 — reusing${RST}`);
  } else if (existsSync(dist)) {
    console.log(`${CYAN}▸ hud${RST}     ${DIM}static :5174 (npm run hud:dev for live reload)${RST}`);
    children.push(spawn("node", ["packages/hud/server.mjs"], { cwd: ROOT, stdio: "inherit" }));
  } else {
    console.log(`${CYAN}▸ hud${RST}     ${DIM}vite dev :5199${RST}`);
    children.push(spawn("npm", ["run", "dev"], { cwd: join(ROOT, "packages", "hud"), stdio: "inherit" }));
  }

  console.log(`\n  HUD  → http://127.0.0.1:5174 (dev: :5199)`);
  console.log(`  TTS  → http://127.0.0.1:9880   ASR → ws://127.0.0.1:8765\n`);

  if (children.length === 0) {
    console.log(`${DIM}everything already running — nothing to hold. Ctrl+C to exit anyway.${RST}`);
  }
  // Stay alive while any child runs; if all exit on their own, report and quit.
  await new Promise((res) => {
    let alive = children.length;
    if (alive === 0) return res();
    for (const c of children) c.on("exit", () => { if (--alive <= 0) res(); });
  });
  if (!shuttingDown) console.log(`${DIM}all children exited.${RST}`);
}

const [, , cmd, ...rest] = process.argv;

switch (cmd) {
  case "help":
  case "--help":
  case "-h":
    banner();
    console.log(`
  ${CYAN}starlight${RST}            the voice dashboard (tui4) — this IS the app
  ${CYAN}starlight up${RST}          engine + HUD together (one process group)
  ${CYAN}starlight hud${RST}         HUD only — vite dev server on :5199
  ${CYAN}starlight ui${RST}          voice dashboard — tui4 (Mono standard; ui tui3 = legacy)
  ${CYAN}starlight voice${RST}       voice menu / control (start|stop|status|mode|gpu|tts)
  ${CYAN}starlight os${RST}          Starlight OS — unified terminal control deck
  ${CYAN}starlight cockpit${RST}     terminal cockpit [moonlight|zero_two]
  ${CYAN}starlight core${RST}        visual core — realtime braille scenes
  ${CYAN}starlight status${RST}      service status table
  ${CYAN}starlight health${RST}      TTS/ASR/LLM/voice-loop telemetry
  ${CYAN}starlight <anything>${RST}  passes through to the Python switchboard
                        (start/stop/restart/logs/fix/watch/mic/chat/tts-say/
                         llm-chat/test/diagnose/…)
`);
    break;
  case undefined:
    // bare `starlight` — straight into the dashboard (tui4)
    process.exit(await new Promise((res) => {
      const p = py(["cli/switchboard.py", "ui", ...rest]);
      p.on("exit", (c) => res(c ?? 1));
    }));
    break;
  case "up":
    await up();
    break;
  case "hud":
    banner();
    process.exit(await run("npm", ["run", "dev"], { cwd: join(ROOT, "packages", "hud") }));
    break;
  case "cockpit":
    process.exit(await new Promise((res) => {
      const p = py(["cli/switchboard.py", "cockpit", ...rest]);
      p.on("exit", (c) => res(c ?? 1));
    }));
    break;
  default:
    // pass-through to the Python switchboard
    process.exit(await new Promise((res) => {
      const p = py(["cli/switchboard.py", cmd, ...rest]);
      p.on("exit", (c) => res(c ?? 1));
    }));
}
