// HOLO-DECK production server — serves dist/ on :5174 AND proxies the engine
// prefixes (same table as vite.config.ts), so the built HUD is fully wired to
// the live engine with zero dev tooling. Zero deps (node:http + node:net).
import { createServer, request as httpRequest } from "node:http";
import { readFile, stat } from "node:fs/promises";
import { join, normalize, extname } from "node:path";
import { fileURLToPath } from "node:url";
import { connect as netConnect, isIP } from "node:net";

const ROOT = join(fileURLToPath(new URL(".", import.meta.url)), "dist");
const PORT = Number(process.env.HOLO_PORT || 5174);
const LOOP_PORT = Number(process.env.HOLO_LOOP_PORT || 8760);
if (!Number.isInteger(LOOP_PORT) || LOOP_PORT < 1 || LOOP_PORT > 65535) {
  throw new Error("HOLO_LOOP_PORT must be a valid local port");
}

// The upstream Host is rewritten below. Validate the browser's original Host
// here so that rewrite cannot hide a non-local authority from the engine.
function localHost(value) {
  if (typeof value !== "string" || !value || /[\s\\/@?#]/.test(value) || value.endsWith(":")) return false;
  try {
    const parsed = new URL("http://" + value);
    const name = parsed.hostname.replace(/^\[|\]$/g, "").toLowerCase();
    return name === "localhost" || name === "::1" || isIP(name) === 4 && name.startsWith("127.");
  } catch {
    return false;
  }
}


const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript",
  ".css": "text/css",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".json": "application/json",
  ".woff2": "font/woff2",
  ".map": "application/json",
};

// Mirror of the vite dev proxy — keep in sync with vite.config.ts.
const PROXY = {
  "/engine": { host: "127.0.0.1", port: 8771 },
  "/tts":    { host: "127.0.0.1", port: 9880 },
  "/fast":   { host: "127.0.0.1", port: 9881 },
  "/asr":    { host: "127.0.0.1", port: 8780 },
  "/router": { host: "127.0.0.1", port: 20128 },
  "/loop":   { host: "127.0.0.1", port: LOOP_PORT },
};

function matchProxy(pathname) {
  for (const [prefix, target] of Object.entries(PROXY)) {
    if (pathname === prefix || pathname.startsWith(prefix + "/")) {
      let rest = pathname.slice(prefix.length) || "/";
      // Frontend polls /asr/health; the :8780 service exposes readiness
      // at /health/ready (its /health is not a route).
      if (prefix === "/asr" && rest === "/health") rest = "/health/ready";
      return { prefix, target, rest };
    }
  }
  return null;
}

const server = createServer(async (req, res) => {
  try {
    const u = new URL(req.url, "http://x");
    const hit = matchProxy(u.pathname);
    if (hit?.prefix === "/loop" && !localHost(req.headers.host)) {
      res.writeHead(403, { "Content-Type": "application/json", "Cache-Control": "no-store" });
      res.end(JSON.stringify({ error: "Local engine controls require a loopback Host." }));
      return;
    }

    // ── proxy: forward to the engine service, stream back (SSE-safe) ──
    if (hit) {
      const { host, port } = hit.target;
      const proxyReq = httpRequest(
        {
          host, port,
          path: hit.rest + u.search,
          method: req.method,
          headers: { ...req.headers, host: `${host}:${port}` },
        },
        (proxyRes) => {
          res.writeHead(proxyRes.statusCode ?? 502, proxyRes.headers);
          proxyRes.pipe(res); // no buffering → SSE streams through
        }
      );
      proxyReq.on("error", () => {
        if (!res.headersSent) res.writeHead(502, { "Content-Type": "text/plain" });
        res.end("engine unreachable");
      });
      req.pipe(proxyReq);
      return;
    }

    // ── static: dist/ with SPA fallback ──
    const urlPath = decodeURIComponent(u.pathname);
    let file = normalize(join(ROOT, urlPath === "/" ? "index.html" : urlPath));
    if (!file.startsWith(ROOT)) {
      res.writeHead(403); res.end("forbidden"); return;
    }
    const s = await stat(file).catch(() => null);
    if (!s || s.isDirectory()) file = join(ROOT, "index.html"); // SPA fallback
    const body = await readFile(file);
    res.writeHead(200, {
      "Content-Type": MIME[extname(file)] || "application/octet-stream",
      "Cache-Control": file.endsWith(".html") ? "no-cache" : "public, max-age=3600",
    });
    res.end(body);
  } catch (e) {
    res.writeHead(500); res.end(String(e));
  }
});

// ── WebSocket upgrade proxy (/engine/ws, /asr/ws) — raw TCP pipe ──
server.on("upgrade", (req, clientSocket, head) => {
  const u = new URL(req.url, "http://x");
  const hit = matchProxy(u.pathname);
  if (!hit) { clientSocket.destroy(); return; }
  if (hit.prefix === "/loop" && !localHost(req.headers.host)) {
    clientSocket.end("HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n");
    return;
  }

  const upstream = netConnect(hit.target.port, hit.target.host, () => {
    const rawHeaders = [
      `${req.method} ${hit.rest + u.search} HTTP/1.1`,
      ...Object.entries(req.headers).map(([k, v]) => `${k}: ${v}`),
      "", "",
    ].join("\r\n");
    upstream.write(rawHeaders);
    if (head?.length) upstream.write(head);
    upstream.pipe(clientSocket);
    clientSocket.pipe(upstream);
  });
  upstream.on("error", () => clientSocket.destroy());
  clientSocket.on("error", () => upstream.destroy());
});

server.listen(PORT, "127.0.0.1", () => {
  console.log(`HOLO-DECK static build → http://127.0.0.1:${PORT} (engine proxy: ${Object.keys(PROXY).join(" ")})`);
});
