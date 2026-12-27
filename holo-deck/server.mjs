// HOLO-DECK static server — production build of the holo-deck UI.
// Serves dist/ on HOLO_PORT (default 5174). Zero deps, no write endpoints.
// P13-D4: also mirrors the vite dev-proxy map so the production client
// reaches the engine + service probes exactly like dev did — without this,
// EventSource hits the SPA fallback (text/html) and every fetch 404s,
// leaving the deck dead/offline.
import http from "node:http";
import httpProxy from "http-proxy";
import { readFile, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DIST = path.join(__dirname, "dist");
const PORT = Number(process.env.HOLO_PORT || 5174);

// same map as vite.config.ts (read-only GET/SSE only — no writes anywhere)
const PROXY = httpProxy.createProxyServer({ ws: false });
const ROUTES = {
  "/engine": { target: "http://127.0.0.1:8771", strip: true },
  "/voice": { target: "http://127.0.0.1:8760", strip: true },
  "/asr": { target: "http://127.0.0.1:8766", strip: true },
  "/tts": { target: "http://127.0.0.1:9880", strip: true },
  "/fast": { target: "http://127.0.0.1:9890", strip: true },
  "/router": { target: "http://127.0.0.1:20128", strip: true },
  "/moon": { target: "http://127.0.0.1:9880", strip: true },
};

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".wasm": "application/wasm",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
  ".mp3": "audio/mpeg",
};

const server = http.createServer(async (req, res) => {
  const urlPath = (req.url || "/").split("?")[0];
  // proxy prefixes first — they must never fall through to the SPA fallback
  const route = Object.keys(ROUTES).find((k) => urlPath === k || urlPath.startsWith(k + "/"));
  if (route && req.method === "GET") {
    const cfg = ROUTES[route];
    if (cfg.strip) req.url = urlPath.slice(route.length) || "/";
    PROXY.web(req, res, { target: cfg.target }, (err) => {
      res.writeHead(502, { "Content-Type": "text/plain" });
      res.end("proxy error");
    });
    return;
  }
  try {
    let p = decodeURIComponent(urlPath);
    if (p === "/") p = "/index.html";
    // resolve under dist/ only — no traversal
    const file = path.normalize(path.join(DIST, p));
    if (!file.startsWith(DIST)) throw new Error("forbidden");
    let st = await stat(file).catch(() => null);
    // SPA-ish fallback: unknown path without extension → index.html
    let finalPath = file;
    if (!st && !path.extname(p)) finalPath = path.join(DIST, "index.html");
    else if (!st) throw Object.assign(new Error("not found"), { code: "ENOENT" });
    const data = await readFile(finalPath);
    res.writeHead(200, {
      "Content-Type": MIME[path.extname(finalPath)] || "application/octet-stream",
      "Cache-Control": "no-cache",
    });
    res.end(data);
  } catch {
    res.writeHead(404, { "Content-Type": "text/plain" });
    res.end("not found");
  }
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`holo-deck static serving ${DIST} on http://127.0.0.1:${PORT} (+ proxy routes: ${Object.keys(ROUTES).join(", ")})`);
});
