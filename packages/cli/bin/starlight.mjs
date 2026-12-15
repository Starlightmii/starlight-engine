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
import { accessSync, constants, existsSync, readFileSync, realpathSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve, isAbsolute } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const xdg = (name, fallback) => {
  const value = process.env[name];
  return value && isAbsolute(value) ? value : join(homedir(),fallback);
};
let installed = {};
try {
  installed = JSON.parse(readFileSync(join(xdg("XDG_CONFIG_HOME",".config"),"starlight","installation.json"),"utf8"));
} catch {}
const rootCandidates = [process.env.STARLIGHT_ROOT, resolve(HERE,"..","..",".."),
  installed.root, join(xdg("XDG_DATA_HOME",".local/share"),"starlight","engine")];
const ROOT = rootCandidates.find(p => typeof p === "string" && existsSync(join(p,"main.py"))
  && existsSync(join(p,"cli","switchboard.py")));
const VENV_PY = "/opt/starlight-venvs/moonlight-v2/bin/python";
const executable = (path) => {
  try { if (typeof path !== "string") return false; accessSync(path, constants.X_OK); return true; }
  catch { return false; }
};
const registeredPython = (() => {
  try {
    return ROOT && realpathSync(installed.root) === realpathSync(ROOT) && executable(installed.python)
      ? installed.python : undefined;
  } catch { return undefined; }
})();
const PY = process.env.STARLIGHT_PYTHON || registeredPython
  || (ROOT && executable(join(ROOT,".venv","bin","python")) ? join(ROOT,".venv","bin","python")
      : executable(VENV_PY) ? VENV_PY : "python3");

const CYAN = "\x1b[36m", DIM = "\x1b[2m", RST = "\x1b[0m", MAG = "\x1b[35m";

function banner() {
  console.log(`${MAG}🌙 STARLIGHT ENGINE${RST} ${DIM}— Moonlight OS${RST}`);
}

function py(args, opts = {}) {
  if (!ROOT) throw new Error("Engine checkout not found. Run scripts/install-launcher.sh from the engine checkout, or set STARLIGHT_ROOT.");
  const child = spawn(PY,args,{cwd:ROOT,stdio:"inherit",...opts});
  child.on("error",e=>{ console.error(e.message); process.exit(127); });
  return child;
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
  const outcomes = [];
  let shuttingDown = false;
  const track = (child, label) => {
    children.push(child);
    outcomes.push(new Promise((resolve) => {
      let settled = false;
      const finish = (code) => {
        if (settled) return;
        settled = true;
        resolve(code);
      };
      child.once("error", (error) => {
        if (settled) return;
        console.error(`${label}: ${error.message}`);
        finish(127);
      });
      child.once("exit", (code, signal) => {
        if (settled) return;
        const status = typeof code === "number" ? code : 1;
        if (status && !shuttingDown) console.error(`${label} exited with ${signal || "status " + status}`);
        finish(status);
      });
      // Keep even an exit observed before the last service probe completes.
      if (typeof child.exitCode === "number") finish(child.exitCode);
      else if (child.signalCode) finish(1);
    }));
  };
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
    track(spawn(PY, ["main.py", "engine"], { cwd: ROOT, stdio: "inherit" }), "engine");
  }

  // 2. Voice loop (:8760) — usually a systemd service; report, don't spawn
  if (await probe("http://127.0.0.1:8760/health")) {
    console.log(`${CYAN}▸ voice${RST}   ${DIM}loop running on :8760${RST}`);
  } else {
    console.log(`${CYAN}▸ voice${RST}   ${DIM}loop offline — start with: starlight voice start${RST}`);
  }

  // 3. HUD — prefer built dist + static server, fall back to vite dev
  const dist = join(ROOT, "packages", "hud", "dist", "index.html");
  if (await probe("http://127.0.0.1:5174/")) {
    console.log(`${CYAN}▸ hud${RST}     ${DIM}already serving on :5174 — reusing${RST}`);
  } else if (existsSync(dist)) {
    console.log(`${CYAN}▸ hud${RST}     ${DIM}static :5174 (npm run hud:dev for live reload)${RST}`);
    track(spawn("node", ["packages/hud/server.mjs"], { cwd: ROOT, stdio: "inherit" }), "HUD");
  } else {
    console.log(`${CYAN}▸ hud${RST}     ${DIM}vite dev :5199${RST}`);
    track(spawn("npm", ["run", "dev"], { cwd: join(ROOT, "packages", "hud"), stdio: "inherit" }), "HUD");
  }

  console.log(`\n  HUD  → http://127.0.0.1:5174 (dev: :5199)`);
  console.log(`  TTS  → http://127.0.0.1:9880   ASR → http://127.0.0.1:8780\n`);

  if (children.length === 0) {
    console.log(`${DIM}everything already running — nothing to hold. Ctrl+C to exit anyway.${RST}`);
  }
  // Stay alive while any child runs; if all exit on their own, report and quit.
  const codes = await Promise.all(outcomes);
  if (!shuttingDown) console.log(`${DIM}all children exited.${RST}`);
  return shuttingDown ? 0 : codes.find((code) => code !== 0) || 0;
}

const [, , cmd, ...rest] = process.argv;
if (["up", "hud"].includes(cmd) && rest.length) {
  const help = rest.length === 1 && ["--help", "-h"].includes(rest[0]);
  (help ? console.log : console.error)(`Usage: starlight ${cmd}`);
  process.exit(help ? 0 : 2);
}
if (!ROOT && !["help","--help","-h"].includes(cmd)) {
  console.error("Starlight engine checkout not found. Run scripts/install-launcher.sh in the engine repository or set STARLIGHT_ROOT.");
  process.exit(1);
}
switch (cmd) {
  case "help":
  case "--help":
  case "-h":
    banner();
    console.log(`
  ${CYAN}starlight${RST}            the voice dashboard (tui4) — this IS the app
  ${CYAN}starlight up${RST}          engine + HUD together (one process group)
  ${CYAN}starlight hud${RST}         HUD only — vite dev server on :5199
  ${CYAN}starlight ui${RST}          the supported Starlight terminal interface
  ${CYAN}starlight voice${RST}       voice menu / control (start|stop|status|mode|gpu|tts)
  ${CYAN}starlight os${RST}          Starlight OS — unified terminal control deck
  ${CYAN}starlight cockpit${RST}     terminal cockpit [moonlight|zero_two]
  ${CYAN}starlight core${RST}        visual core — realtime braille scenes
  ${CYAN}starlight status${RST}      actual provider settings/test result + service state
  ${CYAN}starlight health${RST}      TTS/ASR/LLM/voice-loop telemetry
  ${CYAN}starlight selftest${RST}    gate check (VRAM/RAM/swap/WER/latency)
  ${CYAN}starlight provider${RST}    status | configure | use | key | test (see --help)
  ${CYAN}starlight <request>${RST}   send a natural-language command through the selected provider
                        (put --mute/--json before the request; -- escapes reserved words)
  Explicit commands: start/stop/restart/logs/fix/watch/mic/chat/tts-say/test/diagnose/…
`);
    break;
  case undefined:
    // bare `starlight` — straight into the dashboard (tui4)
    process.exit(await new Promise((res) => {
      const p = py(["main.py", "ui", ...rest]);
      p.on("exit", (c) => res(c ?? 1));
    }));
    break;
  case "up":
    process.exitCode = await up();
    break;
  case "hud":
    banner();
    process.exit(await run("npm", ["run", "dev"], { cwd: join(ROOT, "packages", "hud") }));
    break;
  case "selftest": {
    // Step 7 gate runner. Exits non-zero when a gate fails.
    banner();
    process.exit(await new Promise((res) => {
      const p = py(["tools/selftest.py", ...rest]);
      p.on("exit", (c) => res(c ?? 1));
    }));
    break;
  }
  case "cockpit":
    process.exit(await new Promise((res) => {
      const p = py(["main.py", "cockpit", ...rest]);
      p.on("exit", (c) => res(c ?? 1));
    }));
    break;
  default:
    // pass-through to the Python switchboard
    process.exit(await new Promise((res) => {
      const p = py(["main.py", cmd, ...rest]);
      p.on("exit", (c) => res(c ?? 1));
    }));
}
