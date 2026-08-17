import { spawn, spawnSync, execSync } from "node:child_process";
import { join } from "node:path";
import { homedir } from "node:os";
import { readFileSync } from "node:fs";

// starlight-reactions — voice + audio reactions to pi's condition matrix.
// Uses the RUNNING Moonlight TTS engine (:9880) only; never starts engine work.
// Duck/restore Spotify around voice via ~/.local/bin/starlight-duck.sh.
// Line pools hot-reload from the vault: system/reaction-lines.json (git-tracked,
// Obsidian-editable). Random variant per trigger, never repeats the previous line,
// falls back to built-ins if the file is missing/invalid.

const TTS = "http://127.0.0.1:9880/say";
const DUCK = join(homedir(), ".local", "bin", "starlight-duck.sh");
const LINES_FILE = join(homedir(), "Documents", "Starlight Memories", "system", "reaction-lines.json");

// ---- built-in fallbacks (same shape as the JSON pools) ----
const BUILTIN: any = {
  conditions: {
    greeting: {
      default: "qiqi",
      night: "zero_two",
      lines: {
        qiqi: ["Hi, Starlight. What are we working on?"],
        zero_two: ["Good night, Starlight. I'm here."],
      },
    },
    praise_response: { voice: "qiqi", variants: ["Thank you, Starlight. That means a lot."] },
    comfort: { voice: "zero_two", variants: ["It's okay, darling. Let's fix it together."] },
    success: { voice: "mi", variants: ["Nice! That worked."] },
    warning: { voice: "mi", variants: ["Careful, Starlight. That command is destructive."] },
    night: { voice: "zero_two", variants: ["Rest, Starlight. I'll watch over the night."] },
    idle_bored: { voice: "qiqi", variants: ["It's quiet here. Are you still around?"] },
    thinking_aloud: { voice: "qiqi", variants: ["Hmm, let me think about that."] },
  },
};

let linesCache: any = null;
let linesCacheMtime = 0;
let lastLineByKey: Record<string, string> = {};

function loadLines(): any {
  try {
    const st = execSync(`stat -c '%Y' ${JSON.stringify(LINES_FILE)}`, { timeout: 3000 }).toString().trim();
    const mtime = parseInt(st, 10);
    if (linesCache && mtime === linesCacheMtime) return linesCache;
    const raw = readFileSync(LINES_FILE, "utf8");
    const parsed = JSON.parse(raw);
    if (!parsed.conditions) throw new Error("no conditions");
    linesCache = parsed;
    linesCacheMtime = mtime;
    return parsed;
  } catch {
    return BUILTIN;
  }
}

function pickLine(key: string): { text: string; voice: string } {
  const cfg = loadLines();
  const cond = cfg.conditions[key];
  if (!cond) return { text: "", voice: "" };

  let pool: string[];
  let voice: string;

  if (key === "greeting") {
    // night-aware: uses the "night" persona pool when late, else default
    const h = hourNow();
    const night = h >= 23 || h < 7;
    voice = night ? (cond.night || cond.default) : cond.default;
    pool = (cond.lines && cond.lines[voice]) || [];
  } else {
    voice = cond.voice;
    pool = cond.variants || [];
  }

  if (pool.length === 0) return { text: "", voice };

  // random pick, never repeat the previous line
  let candidates = pool;
  const prev = lastLineByKey[key];
  if (prev && pool.length > 1) candidates = pool.filter((l: string) => l !== prev);
  const text = candidates[Math.floor(Math.random() * candidates.length)];
  lastLineByKey[key] = text;
  return { text, voice };
}

// Anti-loop throttles (ms)
const THROTTLE_MS: Record<string, number> = {
  success: 300_000, // 5 min
  greeting: 60_000,
  failure: 60_000,
  warning: 90_000,
  praise: 120_000,
};

const lastFired: Record<string, number> = {};
function throttled(key: string): boolean {
  const now = Date.now();
  if (now - (lastFired[key] || 0) < (THROTTLE_MS[key] || 0)) return true;
  lastFired[key] = now;
  return false;
}

function freeVramMiB(): number {
  try {
    const out = spawnSync("nvidia-smi", ["--query-gpu=memory.free", "--format=csv,noheader,nounits"], { timeout: 5000 });
    const n = parseInt((out.stdout || "").toString().trim(), 10);
    return Number.isFinite(n) ? n : 4096;
  } catch {
    return 4096;
  }
}

// Voice already resident? The engine keeps loaded voices in VRAM (5.5GB once
// loaded). Speaking a resident voice costs ~nothing; only loading a COLD voice
// needs headroom. Guard only the cold path.
function voiceLoaded(voice: string): boolean {
  try {
    const out = spawnSync("curl", ["-sf", "-m", "5", "http://127.0.0.1:9880/health"], { timeout: 6000 });
    const h = JSON.parse((out.stdout || "").toString() || "{}");
    return Array.isArray(h.voices_loaded) && h.voices_loaded.includes(voice);
  } catch {
    return false;
  }
}

function runDuck(mode: "duck" | "restore") {
  try {
    const p = spawn("bash", [DUCK, mode], { detached: true, stdio: "ignore" });
    p.unref();
  } catch {}
}

function speak(text: string, voice: string) {
  if (!text) return;
  const cold = !voiceLoaded(voice);
  if (cold && freeVramMiB() < 3000) { try { console.error("[starlight-reactions] skipped voice=" + voice + " cold vram=" + freeVramMiB()); } catch {} return; }
  runDuck("duck"); // graceful no-op without Spotify
  const body = JSON.stringify({ text, voice, play: true, file: false });
  const http = require("node:http") as typeof import("node:http");
  const req = http.request(
    TTS,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) },
    },
    (res) => {
      res.on("data", () => {});
      res.on("end", () => {
        // Restore volume after the voice line + small delay
        setTimeout(() => runDuck("restore"), 1500);
      });
    }
  );
  req.on("error", (e: any) => { try { console.error("[starlight-reactions] req error: " + (e && e.message)); } catch {} runDuck("restore"); });
  req.write(body);
  req.end();
}

function hourNow(): number {
  try {
    return new Date().getHours();
  } catch {
    return 12;
  }
}

function speakCondition(key: string) {
  const { text, voice } = pickLine(key);
  if (text) speak(text, voice);
}

// ---- condition matrix (regex) ----
const PRAISE_RE = /\b(good|great|nice|love|amazing|awesome|beautiful)\b/i;
const SUCCESS_RE = /\b(pass(ed)?|success|successful|complete|done|succeeded|all green|fixed)\b/i;
const FAILURE_RE = /\b(fail(ed)?|error|failed|broken|crash|exception|cannot build|couldn't|could not)\b/i;
const DANGER_RE = /\b(rm -rf|dd if=|mkfs|:\(\)|fork bomb)\b/;

export default function (pi: any) {
  let userLastText = "";
  let assistantFinalText = "";
  let toolErrorText = "";
  let greeted = false;

  try { console.error("[starlight-reactions] extension registered"); } catch {}

  pi.on("session_start", async () => {
    greeted = false;
    assistantFinalText = "";
    toolErrorText = "";
  });

  pi.on("message_update", async (event: any) => {
    const msg = event.message;
    if (!msg) return;

    // Capture last user text (for praise detection)
    if (msg.role === "user" && typeof msg.content === "string") {
      userLastText = msg.content;
      return;
    }

    // Reconstruct assistant final text from stream deltas
    if (msg.role === "assistant" && event.assistantMessageEvent) {
      const se = event.assistantMessageEvent;
      if (se.type === "text_delta" && se.delta) {
        assistantFinalText += se.delta;
      } else if (se.type === "text_end") {
        // Final: run condition matrix on the complete assistant text
        // Greeting (once per session)
        if (!greeted) {
          greeted = true;
          if (!throttled("greeting")) speakCondition("greeting");
          return;
        }
        // Praise (user said something nice)
        if (PRAISE_RE.test(userLastText) && !throttled("praise")) {
          speakCondition("praise_response");
          return;
        }
        // Failure (tool errored or assistant admitted failure)
        if ((toolErrorText || FAILURE_RE.test(assistantFinalText)) && !throttled("failure")) {
          speakCondition("comfort");
          return;
        }
        // Success
        if (SUCCESS_RE.test(assistantFinalText) && !throttled("success")) {
          speakCondition("success");
        }
      }
    }
  });

  pi.on("tool_execution_start", async (event: any) => {
    // Warning: destructive command detected
    if (event.toolName === "bash" && DANGER_RE.test(event.args || "")) {
      if (!throttled("warning")) speakCondition("warning");
    }
  });

  pi.on("tool_execution_end", async (event: any) => {
    if (event.toolName === "bash" && event.isError) {
      toolErrorText = String(event.args || "") + " " + String(event.error || "");
    }
  });

  pi.on("agent_end", async () => {
    assistantFinalText = "";
    toolErrorText = "";
  });
}
