#!/usr/bin/env node
// starlight-tg-companion — Moonlight companion Telegram bot.
// Zero-dep Node>=18. Own token, SINGLE long-poller. Token hot-reload + graceful idle.
const http = require("node:http");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawn, execFile } = require("node:child_process");

const HOME = os.homedir();
const ENV_FILE = path.join(HOME, ".config", "starlight-stack", "telegram-companion.env");
const STATE_FILE = path.join(HOME, ".local", "share", "starlight-stack", "companion-state.json");
const PERSONA_FILE = path.join(HOME, ".local", "share", "starlight-stack", "companion-persona");
const BRIEF_DIR = path.join(HOME, "Documents", "Starlight Memories", "briefs");
const BRIEF = 4301;
const API = "https://api.telegram.org";
const SAY_SH = path.join(HOME, ".local", "bin", "starlight-tg-say.sh");
const TRANSCRIBE = path.join(HOME, "Projects", "starlight-stack", "tg-companion", "transcribe.py");
const PERSONAS = ["qiqi", "mi", "zero_two"];

[path.dirname(STATE_FILE), path.dirname(PERSONA_FILE)].forEach((d) => fs.mkdirSync(d, { recursive: true }));

let token = "", allowSet = new Set();
let last = null;       // last allowed inbound {chat_id, message_id}
let livePi = null;
let lastReactAt = 0, bootSel = 0;
let offset = 0;

// --- T3/T4 state ---
const APPROV_DIR = path.join(HOME, ".local", "share", "starlight-stack", "approvals");
const MOON_OUT = path.join(HOME, ".hermes", "moonlight-tts", "output");
fs.mkdirSync(APPROV_DIR, { recursive: true });
const turns = {};            // chat -> [ {role,text} ] last 20 (continuity)
const lastOf = {};           // chat -> last {chat_id,message_id}
function addTurn(chat, role, text) {
  turns[chat] = turns[chat] || [];
  turns[chat].push({ role, text: String(text || "").slice(0, 4000) });
  if (turns[chat].length > 20) turns[chat].shift();
}
function ctxFor(chat) {
  const h = (turns[chat] || []).map((t) => `${t.role === "user" ? "User" : "You"}: ${t.text}`).join("\n");
  return h ? "Recent conversation for continuity (refer to it if relevant):\n" + h : "";
}
function approvePath(id) { return path.join(APPROV_DIR, String(id).replace(/[^A-Za-z0-9_-]/g, "") + ".json"); }
function writeApproval(id, status) {
  const f = approvePath(id); fs.writeFileSync(f, JSON.stringify({ id, status, ts: Date.now() })); return f;
}
function listApprovals() { try { return fs.readdirSync(APPROV_DIR).filter((n) => n.endsWith(".json")); } catch { return []; } }
async function decideApproval(id, ok, chatId) {
  const f = writeApproval(id, ok ? "approved" : "denied");
  await sendText(chatId, `Approval ${id}: ${ok ? "✅ approved" : "❌ denied"} (${f})`); return f;
}
function composeScreenCaption() {
  let ws = "?"; try { const j = JSON.parse(execFileSync0("hyprctl", ["activeworkspace", "-j"])); ws = (j && (j.name || String(j.id))) || "?"; } catch {}
  let svc = 0; try { svc = execFileSync0("systemctl", ["--user", "list-units", "--type=service", "--state=active", "--no-legend"]).split(/\r?\n/).filter(Boolean).length; } catch { svc = 0; }
  return `🖥 workspace ${ws} · ${svc} active service units · ${new Date().toLocaleTimeString()}`;
}
function execFileSync0(cmd, args) { try { return require("node:child_process").execFileSync(cmd, args, { encoding: "utf8", timeout: 5000 }); } catch { return ""; } }

const log = (...m) => console.log(`[${new Date().toISOString().slice(11, 19)} companion]`, ...m);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const isAllowed = (id) => allowSet.has(String(id));
const persona = () => (fs.existsSync(PERSONA_FILE) ? fs.readFileSync(PERSONA_FILE, "utf8").trim() : "qiqi");

function reloadCfg() {
  let t = "", a = "";
  try {
    for (const ln of fs.readFileSync(ENV_FILE, "utf8").split(/\r?\n/)) {
      if (!ln || ln.trim().startsWith("#")) continue;
      const i = ln.indexOf("="); if (i < 0) continue;
      const k = ln.slice(0, i).trim(), v = ln.slice(i + 1).trim();
      if (k === "TG_TOKEN") t = v; else if (k === "TG_ALLOWED_USERS") a = v;
    }
  } catch {}
  allowSet = new Set(a.split(/[\s,]+/).map((x) => x.replace(/\D/g, "")).filter(Boolean));
  if (t !== token) {
    const old = !!token; token = t; bootSel = Date.now();
    log(old ? "token changed -> restart poll" : t ? "token loaded -> active" : "no token -> idle");
    return true;
  }
  return false;
}

// ---------- Telegram API ----------
async function tcall(method, body) {
  if (!token) throw new Error("no token");
  const r = await fetch(`${API}/bot${token}/${method}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  const j = await r.json().catch(() => ({}));
  if (!j.ok) throw new Error(String(j.description || JSON.stringify(j)).slice(0, 220));
  return j.result ?? null;
}
async function tform(method, fd) {
  if (!token) throw new Error("no token");
  const r = await fetch(`${API}/bot${token}/${method}`, { method: "POST", body: fd });
  const j = await r.json().catch(() => ({}));
  if (!j.ok) throw new Error(String(j.description || JSON.stringify(j)).slice(0, 220));
  return j.result ?? null;
}
async function sendHTML(chatId, html) {
  try { return await tcall("sendMessage", { chat_id: chatId, text: html, parse_mode: "HTML" }); }
  catch { return await tcall("sendMessage", { chat_id: chatId, text: (html).replace(/<[^>]+>/g, "").slice(0, 4000) }); }
}
async function sendText(chatId, text) {
  const s = String(text ?? ""); if (!s) return;
  for (let i = 0; i < s.length; i += 3900) await sendHTML(chatId, esc(s.slice(i, i + 3900)));
}
async function react(chatId, msgId, emoji) {
  if (!chatId || !msgId) return; const now = Date.now(); if (now - lastReactAt < 1200) return; lastReactAt = now;
  try { await tcall("setMessageReaction", { chat_id: chatId, message_id: msgId, reaction: [{ type: "emoji", emoji }] }); } catch {}
}

// ---------- reaction + approval + forever bridge :4301 ----------
const EMOJI = { received: "👀", tool: "⚡", success: "✅", failure: "💀", praise: "❤️" };
let lastForeverAt = 0;
async function foreverAlert(chatId, reason) {
  if (!chatId) return;
  try { await sendText(chatId, `🔔 forever ALERT — ${reason || "breaker tripped"}`); } catch {}
  try {
    const r = await run(["bash", SAY_SH, "Moonlight alert. The forever loop stopped.", "qiqi"], 60000);
    const ogg = (r.out || "").trim();
    if (ogg && fs.existsSync(ogg)) {
      const fd = new FormData();
      fd.append("chat_id", String(chatId));
      fd.append("voice", new Blob([fs.readFileSync(ogg)], { type: "audio/ogg" }), "alert.ogg");
      await tform("sendVoice", fd); safeRm(ogg);
    }
  } catch {}
}
const bridge = http.createServer((req, res) => {
  let b = ""; req.on("data", (d) => (b += d)); req.on("end", () => {
    res.writeHead(200, { "Content-Type": "application/json" });
    const send = (o) => res.end(JSON.stringify(o));
    let ev; try { ev = JSON.parse(b || "{}"); } catch { return send({ ok: false }); }
    if (req.url && req.url.startsWith("/approve-request")) {
      (async () => {
        const id = String(ev.id || Date.now());
        const f = approvePath(id); fs.writeFileSync(f, JSON.stringify({ id, status: "pending", text: ev.text || "", ts: Date.now() }));
        if (last && token) {
          try { await tcall("sendMessage", { chat_id: last.chat_id, text: `Approve? ${esc(ev.text || "")}`, parse_mode: "HTML",
            reply_markup: { inline_keyboard: [[{ text: "✅ Approve", callback_data: `appr:${id}:1` }, { text: "❌ Deny", callback_data: `appr:${id}:0` }]] } }); } catch {}
        }
        send({ ok: true, id });
      })();
      return;
    }
    if (req.url && req.url.startsWith("/approve-decision")) {
      (async () => {
        const id = String(ev.id || ""); const ok = ev.ok === true || ev.ok === "true" || ev.ok === 1 || ev.ok === "1";
        try { await decideApproval(id, ok, last ? last.chat_id : 0); } catch {}
        send({ ok: true, id, status: ok ? "approved" : "denied" });
      })();
      return;
    }
    if (ev.type === "forever_progress") {
      (async () => {
        const now = Date.now();
        if (now - lastForeverAt >= 600000 && last && token) {   // throttle: 10 min
          lastForeverAt = now;
          try { await sendText(last.chat_id, `🔁 forever iter ${ev.iter || "?"} [${ev.project || ""}]: ${ev.commit || "…"}`); } catch {}
          try { await cmdEmote(last.chat_id); } catch {}        // determined/think family
        }
        send({ ok: true, kind: "forever_progress" });
      })();
      return;
    }
    if (ev.type === "forever_alert") {
      (async () => {
        if (last) { try { await foreverAlert(last.chat_id, ev.reason); } catch {} }
        send({ ok: true, kind: "forever_alert" });
      })();
      return;
    }
    const em = EMOJI[ev.type];
    if (em && last) { try { react(last.chat_id, last.message_id, em); } catch {} }
    send({ ok: true, emoji: em || null });
  });
});
// (listened inside main() so require() for tests does not bind the port)

// ---------- helpers ----------
function run(cmd, timeout = 30000, input) {
  return new Promise((res) => execFile(cmd[0], cmd.slice(1), { timeout, maxBuffer: 128 * 1024 * 1024, encoding: "utf8", input },
    (e, so, se) => res({ ok: !e, out: so || "", err: se || "" })));
}
function latestBrief() {
  try { if (!fs.existsSync(BRIEF_DIR)) return null; const f = fs.readdirSync(BRIEF_DIR).filter((n) => /\.(md|txt)$/.test(n)).sort().pop(); if (!f) return null; return fs.readFileSync(path.join(BRIEF_DIR, f), "utf8").slice(0, 800); } catch { return null; }
}

// ---------- pi turn ----------
function piPrompt(prompt) {
  return new Promise((resolve) => {
    if (livePi) { try { livePi.kill("SIGKILL"); } catch {} livePi = null; }
    const p = spawn("pi", ["-p", "--no-tools", "--no-context-files", prompt], { stdio: ["ignore", "pipe", "inherit"] });
    livePi = p;
    let buf = ""; p.stdout.on("data", (d) => { buf += d.toString(); });
    let stable = 0;
    const kill = () => { try { p.kill("SIGKILL"); } catch {} if (livePi === p) livePi = null; };
    const tick = () => {
      if (buf.trim()) { if (!stable) stable = Date.now(); else if (Date.now() - stable > 900) { kill(); return resolve(buf.trim()); } }
      else stable = 0;
      if (p.exitCode === null) { if (Date.now() - (bootSel || start) < 0) {} timer = setTimeout(tick, 300); }
      else { kill(); resolve(buf.trim()); }
    };
    let start = Date.now(); let timer = null;
    const guard = setTimeout(() => { kill(); resolve(buf.trim()); }, 70_000);
    p.on("exit", () => { clearTimeout(guard); if (timer) clearTimeout(timer); resolve(buf.trim()); });
    tick();
  });
}

// ---------- command dispatch ----------
async function handleMessage(msg) {
  const chat = msg.chat && msg.chat.id, mid = msg.message_id, tid = msg.from && msg.from.id;
  if (!chat || !isAllowed(tid)) return;   // disallowed users fully ignored
  last = { chat_id: chat, message_id: mid };
  const text = msg.text || msg.caption || "";
  const ent = (msg.entities || []).find((e) => e.type === "bot_command");
  let cmdname = "", arg = "";
  if (ent) { cmdname = text.slice(ent.offset, ent.offset + ent.length); arg = text.slice(ent.offset + ent.length).trim().replace(/^@\w+/, "").trim(); }

  if (!cmdname) { // plain message -> pi turn
    addTurn(chat, "user", text);
    react(chat, mid, "👀");
    await sendText(chat, "… thinking");
    const prefix = ctxFor(chat);
    const full = prefix ? `${prefix}\n\nUser: ${text}` : text;
    const ans = await piPrompt(full);
    addTurn(chat, "assistant", ans);
    react(chat, mid, /error|fail|except|cannot/i.test(ans) ? "💀" : "✅");
    await sendText(chat, ans); return;
  }
  if (cmdname === "/persona" && arg) {
    if (PERSONAS.includes(arg)) { fs.writeFileSync(PERSONA_FILE, arg); await sendText(chat, `persona -> ${arg}`); }
    else await sendText(chat, `persona: ${persona()} | ${PERSONAS.join(" | ")}`);
  } else if (cmdname === "/stop") {
    if (livePi) { try { livePi.kill("SIGKILL"); } catch {} livePi = null; await sendText(chat, "stopped pi turn"); }
    else await sendText(chat, "no pi turn running");
  } else if (cmdname === "/status") { await cmdStatus(chat); }
  else if (cmdname === "/services") { const r = await run(["bash", "-lc", "systemctl --user list-units --type=service --state=active --no-legend --no-pager | awk '{print $1}' | head -40"]); await sendText(chat, r.out && r.out.trim() ? r.out.trim() : "none"); }
  else if (cmdname === "/now") { const r = await run(["playerctl", "-p", "spotify", "metadata", "--format", "{{artist}} --- {{title}}"]); await sendText(chat, r.out.trim() || "nothing playing"); }
  else if (cmdname === "/brief") { const b = latestBrief(); await sendText(chat, b ? b : "no briefing yet"); }
  else if (cmdname === "/voice") { await cmdVoice(chat, arg || "hi"); }
  else if (cmdname === "/screen") { await cmdScreen(chat); }
  else if (cmdname === "/approve") { await decideApproval(arg, true, chat); }
  else if (cmdname === "/deny") { await decideApproval(arg, false, chat); }
  else if (cmdname === "/approvals") { const L = listApprovals(); await sendText(chat, L.length ? L.join("\n") : "no approvals pending"); }
  else if (cmdname === "/emote") { await cmdEmote(chat); }
  else if (cmdname === "/help") { await sendText(chat, "/persona /stop /status /services /now /brief /voice /screen /emote /approve <id> /deny <id> /approvals /help"); }
  else { const ans = await piPrompt(text); await sendText(chat, ans); }
  return;
}

async function cmdStatus(chat) {
  const me = await tcall("getMe").catch(() => null);
  const svc = await run(["bash", "-c", "for u in starlight-tg-companion pi-telegram hermes-gateway moonlight-tts; do printf '%s=%s ' $u $(systemctl --user is-active $u.service 2>/dev/null || echo absent); done"]);
  await sendText(chat, `companion: ${me ? "@" + me.username : "offline (no token)"}\n${(svc.out || "").trim()}`);
}
async function cmdVoice(chat, text) {
  if (!fs.existsSync(SAY_SH)) { await sendText(chat, "voice helper missing: " + SAY_SH); return; }
  const r = await run(["bash", SAY_SH, text, persona()], 60000);
  const ogg = (r.out || "").trim();
  if (!ogg || !fs.existsSync(ogg)) { await sendText(chat, "voice failed: " + ((r.err || r.out) || "").slice(0, 200)); return; }
  const fd = new FormData();
  fd.append("chat_id", String(chat));
  fd.append("voice", new Blob([fs.readFileSync(ogg)], { type: "audio/ogg" }), "voice.ogg");
  await tform("sendVoice", fd); safeRm(ogg);
}
async function cmdScreen(chat) {
  const img = "/tmp/companion-shot-" + Date.now() + ".png";
  const cap = composeScreenCaption();
  const r = await run(["grim", img]); if (!r.ok) { await sendText(chat, "screen failed: " + (r.err || "").slice(0, 120)); return; }
  const fd = new FormData();
  fd.append("chat_id", String(chat)); fd.append("photo", new Blob([fs.readFileSync(img)], { type: "image/png" }), "shot.png");
  fd.append("caption", cap.substring(0, 1000));
  await tform("sendPhoto", fd); safeRm(img);
}
async function cmdEmote(chat) {
  let src = null;
  try {
    src = fs.readdirSync(MOON_OUT).filter((n) => /\.(png|jpe?g|webp)$/i.test(n))
      .map((n) => path.join(MOON_OUT, n)).sort((a, b) => fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs)[0] || null;
  } catch {}
  if (!src) { await sendText(chat, "no moonlight frame available yet"); return; }
  const webp = "/tmp/companion-emote-" + Date.now() + ".webp";
  const r = await run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vf", "scale=512:-1", "-an", webp]);
  if (!r.ok || !fs.existsSync(webp)) { await sendText(chat, "emote conversion failed: " + (r.err || "").slice(0, 120)); return; }
  try { const fd = new FormData(); fd.append("chat_id", String(chat)); fd.append("sticker", new Blob([fs.readFileSync(webp)], { type: "image/webp" }), "emote.webp"); await tform("sendSticker", fd); }
  catch { const fd2 = new FormData(); fd2.append("chat_id", String(chat)); fd2.append("photo", new Blob([fs.readFileSync(webp)], { type: "image/webp" }), "emote.webp"); await tform("sendPhoto", fd2); }
  safeRm(webp);
}
async function handleCallback(cq) {
  const chat = cq.message && cq.message.chat && cq.message.chat.id;
  const from = cq.from && cq.from.id;
  if (!chat || !isAllowed(from)) return;
  last = { chat_id: chat, message_id: cq.message.message_id };
  const m = (cq.data || "").match(/^appr:(.*?):([01])$/);
  if (m) await decideApproval(m[1], m[2] === "1", chat);
  try { await tcall("answerCallbackQuery", { callback_query_id: cq.id, text: "ok" }); } catch {}
}

function safeRm(p) { try { fs.rmSync(p, { force: true }); } catch {} }

// ---------- poll loop ----------
async function pollOnce() {
  if (!token) return;
  const body = { timeout: 25, offset: offset + 1 };
  const r = await fetch(`${API}/bot${token}/getUpdates`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!j.ok) {
    if (String(j.description || "").includes("Conflict")) log("409 conflict (duplicate poller?) — backing off 5s");
    else if (String(j.description || "").includes("terminated")) log("getUpdates terminated — retry");
    else log("poll err: ", (j.description || "unknown").slice(0, 120));
    return;
  }
  for (const u of j.result || []) {
    offset = Math.max(offset, u.update_id);
    if (u.callback_query) { handleCallback(u.callback_query).catch((e) => log("cb err", (e && e.message) || e)); continue; }
    if (!u.message) continue;
    handleMessage(u.message).catch((e) => log("handle err", (e && e.message) || e, null));
  }
  try { fs.writeFileSync(STATE_FILE, JSON.stringify({ offset, ts: Date.now() })); } catch {}
}

async function runPollLoop() {
  while (true) {
    try { await pollOnce(); } catch (e) { log("poll loop error:", (e && e.message) || e); }
    await sleep(300);
  }
}

async function main() {
  reloadCfg();
  setInterval(reloadCfg, 30000);        // token hot-reload
  offset = parseInt((() => { try { return JSON.parse(fs.readFileSync(STATE_FILE, "utf8")).offset; } catch { return "0"; } })(), 10) || 0;
  if (token) log(`starting poll from offset ${offset}`);
  bridge.listen(BRIEF, "127.0.0.1", () => log(`bridge on 127.0.0.1:${BRIEF}/event · /approve-request`));
  runPollLoop();
}
if (require.main === module) {
  main().catch((e) => { log("fatal:", (e && e.message) || e); process.exit(1); });
}
module.exports = { addTurn, ctxFor, writeApproval, decideApproval, listApprovals, composeScreenCaption, esc };