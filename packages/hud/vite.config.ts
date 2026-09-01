import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// §0 CONNECTION LAYER — all backend access through the dev proxy.
// Zero engine changes, no CORS hacks. Engine stays read-only.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5199,
    host: "127.0.0.1",
    proxy: {
      "/engine": {
        target: "http://127.0.0.1:8771",
        changeOrigin: true,
        ws: true,
        rewrite: (p) => p.replace(/^\/engine/, ""),
      },
      "/tts": {
        target: "http://127.0.0.1:9880",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/tts/, ""),
      },
      "/fast": {
        target: "http://127.0.0.1:9881",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/fast/, ""),
      },
      "/asr": {
        target: "http://127.0.0.1:8766",
        changeOrigin: true,
        ws: true,
        rewrite: (p) => p.replace(/^\/asr/, ""),
      },
      "/router": {
        target: "http://127.0.0.1:20128",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/router/, ""),
      },
      // Voice-loop HTTP (pre-existing POST /chat text box)
      "/loop": {
        target: "http://127.0.0.1:8760",
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/loop/, ""),
      },
    },
  },
  build: { chunkSizeWarningLimit: 1600 },
});
