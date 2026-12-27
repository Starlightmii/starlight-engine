import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// READ-ONLY CLIENT — all engine access is GET/SSE through this proxy.
// No write endpoints are called anywhere in this codebase.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5177,
    host: "127.0.0.1",
    proxy: {
      "/engine": {
        target: "http://127.0.0.1:8771",
        changeOrigin: true,
        ws: false, // SSE only — plain HTTP long-stream
        rewrite: (p) => p.replace(/^\/engine/, ""),
      },
      // Phase 5: read-only voice status (:8760) for power/lock/persona/Canvas
      "/voice": {
        target: "http://127.0.0.1:8760",
        changeOrigin: true,
        ws: false,
        rewrite: (p) => p.replace(/^\/voice/, ""),
      },
      // P12: service probes — real endpoints, proxied (Vite 404 previously
      // counted as "up" in getReachable, so the services panel could never
      // show a real outage)
      "/asr": {
        target: "http://127.0.0.1:8766",
        changeOrigin: true,
        ws: false,
        rewrite: (p) => p.replace(/^\/asr/, ""),
      },
      "/tts": {
        target: "http://127.0.0.1:9880",
        changeOrigin: true,
        ws: false,
        rewrite: (p) => p.replace(/^\/tts/, ""),
      },
      "/fast": {
        target: "http://127.0.0.1:9890",
        changeOrigin: true,
        ws: false,
        rewrite: (p) => p.replace(/^\/fast/, ""),
      },
      "/router": {
        target: "http://127.0.0.1:20128",
        changeOrigin: true,
        ws: false,
        rewrite: (p) => p.replace(/^\/router/, ""),
      },
      // P9b: moonlight TTS voice registry — read-only GET /voices
      "/moon": {
        target: "http://127.0.0.1:9880",
        changeOrigin: true,
        ws: false,
        rewrite: (p) => p.replace(/^\/moon/, ""),
      },
    },
  },
});