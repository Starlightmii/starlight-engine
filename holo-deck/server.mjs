// HOLO-DECK static server — production build of the holo-deck UI.
// Serves dist/ on HOLO_PORT (default 5174). Zero deps, no write endpoints.
import http from "node:http";
import { readFile, stat } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const DIST = path.join(__dirname, "dist");
const PORT = Number(process.env.HOLO_PORT || 5174);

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
  try {
    let urlPath = decodeURIComponent((req.url || "/").split("?")[0]);
    if (urlPath === "/") urlPath = "/index.html";
    // resolve under dist/ only — no traversal
    const file = path.normalize(path.join(DIST, urlPath));
    if (!file.startsWith(DIST)) throw new Error("forbidden");
    let st = await stat(file).catch(() => null);
    // SPA-ish fallback: unknown path without extension → index.html
    let finalPath = file;
    if (!st && !path.extname(urlPath)) finalPath = path.join(DIST, "index.html");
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
  console.log(`holo-deck static serving ${DIST} on http://127.0.0.1:${PORT}`);
});
