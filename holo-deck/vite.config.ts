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