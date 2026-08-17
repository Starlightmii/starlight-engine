#!/usr/bin/env node
/**
 * moonlight-mcp — zero-dependency stdio MCP server wrapping the running
 * Moonlight TTS engine (:9880). Exposes: say, voices, health, stop.
 * Uses JSON-RPC 2.0 over stdio (MCP protocol).
 */
"use strict";

const BASE = "http://127.0.0.1:9880";

// ---- tiny JSON-RPC/MCP stdio plumbing ----
const pending = new Map();
let nextId = 1;

function send(obj) {
  process.stdout.write(JSON.stringify(obj) + "\n");
}

function httpJson(method, path, body) {
  return new Promise((resolve, reject) => {
    const u = new URL(BASE + path);
    const payload = body ? JSON.stringify(body) : null;
    const req = require("http").request(
      u,
      {
        method,
        headers: {
          "Content-Type": "application/json",
          ...(payload ? { "Content-Length": Buffer.byteLength(payload) } : {}),
        },
      },
      (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("end", () => {
          try {
            resolve({ status: res.statusCode, body: data ? JSON.parse(data) : {} });
          } catch (e) {
            resolve({ status: res.statusCode, body: data });
          }
        });
      }
    );
    req.on("error", reject);
    if (payload) req.write(payload);
    req.end();
  });
}

async function handle(method, params) {
  switch (method) {
    case "initialize":
      return {
        protocolVersion: params && params.protocolVersion ? params.protocolVersion : "2024-11-05",
        capabilities: { tools: {} },
        serverInfo: { name: "moonlight", version: "1.0.0" },
      };
    case "notifications/initialized":
    case "initialized":
      return null;
    case "tools/list":
      return {
        tools: [
          {
            name: "say",
            description: "Speak text through Moonlight TTS. voice: qiqi|mi|zero_two. play=true plays on speakers; file=true returns a file path.",
            inputSchema: {
              type: "object",
              properties: {
                text: { type: "string", description: "Text to speak (keep under ~60 words)" },
                voice: { type: "string", enum: ["qiqi", "mi", "zero_two"], default: "qiqi" },
                play: { type: "boolean", default: true },
                file: { type: "boolean", default: false },
              },
              required: ["text"],
            },
          },
          {
            name: "voices",
            description: "List loaded voices + their configs.",
            inputSchema: { type: "object", properties: {} },
          },
          {
            name: "health",
            description: "Engine health + VRAM + loaded voices.",
            inputSchema: { type: "object", properties: {} },
          },
          {
            name: "stop",
            description: "Halt current TTS playback (barge-in).",
            inputSchema: { type: "object", properties: {} },
          },
        ],
      };
    case "tools/call":
      return await callTool(params.name, params.arguments || {});
    case "ping":
      return {};
    default:
      return { error: { code: -32601, message: `unknown method ${method}` } };
  }
}

async function callTool(name, args) {
  try {
    if (name === "say") {
      const r = await httpJson("POST", "/say", {
        text: args.text,
        voice: args.voice || "qiqi",
        play: args.play !== false,
        file: !!args.file,
      });
      if (r.status !== 200) return { content: [{ type: "text", text: `error ${r.status}: ${JSON.stringify(r.body)}` }], isError: true };
      return { content: [{ type: "text", text: JSON.stringify(r.body) }] };
    }
    if (name === "voices") {
      const r = await httpJson("GET", "/voices", null);
      return { content: [{ type: "text", text: JSON.stringify(r.body) }] };
    }
    if (name === "health") {
      const r = await httpJson("GET", "/health", null);
      return { content: [{ type: "text", text: JSON.stringify(r.body) }] };
    }
    if (name === "stop") {
      const r = await httpJson("POST", "/stop", {});
      return { content: [{ type: "text", text: JSON.stringify(r.body) }] };
    }
    return { content: [{ type: "text", text: `unknown tool ${name}` }], isError: true };
  } catch (e) {
    return { content: [{ type: "text", text: `engine unreachable: ${e.message}` }], isError: true };
  }
}

// ---- readline loop ----
let inflight = 0;
const rl = require("readline").createInterface({ input: process.stdin, terminal: false });
rl.on("line", async (line) => {
  line = line.trim();
  if (!line) return;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch (e) {
    return;
  }
  inflight++;
  try {
    const result = await handle(msg.method, msg.params);
    if (msg.id !== undefined && result !== null) {
      if (result.error) send({ jsonrpc: "2.0", id: msg.id, error: result.error });
      else send({ jsonrpc: "2.0", id: msg.id, result });
    }
  } catch (e) {
    if (msg.id !== undefined) send({ jsonrpc: "2.0", id: msg.id, error: { code: -32603, message: String(e.message || e) } });
  } finally {
    inflight--;
    maybeExit();
  }
});
function maybeExit() {
  if (rl.closed && inflight === 0) process.exit(0);
}
rl.on("close", () => maybeExit());
