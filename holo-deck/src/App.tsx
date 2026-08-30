import { useEffect, useState } from "react";
import { useHolo, startMouthTicker, stopMouthTicker, startMock } from "./store";
import { startConnections } from "./connections";
import { PersonaNameplate, Vitals, WakeMeter, Transcript, EventTicker, Latency } from "./panels";
import { HoloScene } from "./scene";
import AsciiAvatar from "./ascii";
import "./styles.css";

// P1 = shell + panels; P2 adds the 3D core/rings; P3 waveform+ripples live in
// the same scene; P4 adds ASCII mode + auto-switch + keyboard; P5 boot polish.
export default function App() {
  const online = useHolo((s) => s.online);
  const view = useHolo((s) => s.view);
  const autoAscii = useHolo((s) => s.autoAscii);
  const fps = useHolo((s) => s.fps);
  const [booted, setBooted] = useState(false);
  const [toast, setToast] = useState("");

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const mock = params.get("mock") === "1";
    if (mock) {
      startMock(); // hermetic: no engine needed
    } else {
      startConnections(); // SSE + GET polls — read-only
    }
    startMouthTicker();
    const t = setTimeout(() => setBooted(true), 900); // boot fade (P5 polishes)
    return () => { clearTimeout(t); stopMouthTicker(); };
  }, []);

  // ── P4: keyboard V/A + FPS meter + auto-switch (FPS<24 sustained, GPU>85%) ──
  useEffect(() => {
    let frames = 0;
    let winStart = performance.now();
    let lowStreak = 0;

    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      const k = e.key.toLowerCase();
      // manual override wins: reset the auto-switch streak so a still-hot
      // meter doesn't immediately clobber the user's explicit choice
      if (k === "v") { lowStreak = 0; useHolo.getState().setView("holo"); setToast(""); }
      if (k === "a") { lowStreak = 0; useHolo.getState().setView("ascii"); setToast(""); }
    };
    window.addEventListener("keydown", onKey);

    const meter = window.setInterval(() => {
      const now = performance.now();
      const fps = (frames * 1000) / (now - winStart);
      frames = 0;
      winStart = now;
      useHolo.getState().setFps(Math.round(fps));

      const st = useHolo.getState();
      // auto-switch conditions (spec: FPS<24 or GPU>85%) — SUSTAINED: both
      // need a 3s streak so a momentary spike (or a single racing poller
      // overwrite) never flips the renderer.
      if (st.view === "holo") {
        const gpuHot = (st.vitals.gpuUtil ?? 0) > 85;
        if (fps < 24 || gpuHot) lowStreak++; else lowStreak = 0;
        if (lowStreak >= 3) {
          st.setView("ascii", true);
          setToast("AUTO → ASCII (performance)");
        }
      } else if (st.view === "ascii" && st.autoAscii) {
        // recover: leave auto-ascii when healthy (fps>40, gpu<70)
        if (fps > 40 && (st.vitals.gpuUtil ?? 0) < 70) {
          lowStreak = 0;
          st.setView("holo", false);
          setToast("AUTO → HOLO (recovered)");
        }
      }
    }, 1000);

    const onFrame = () => { frames++; requestAnimationFrame(onFrame); };
    const raf = requestAnimationFrame(onFrame);

    return () => {
      window.removeEventListener("keydown", onKey);
      window.clearInterval(meter);
      cancelAnimationFrame(raf);
    };
  }, []);

  // toast auto-clear
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(""), 2600);
    return () => clearTimeout(t);
  }, [toast]);

  return (
    <div style={{ position: "relative", width: "100%", height: "100%" }}>
      {/* 3D scene (P2/P3) — hidden (unmounted) in ascii mode to save GPU */}
      {view === "holo" && <HoloScene />}
      {/* ASCII avatar (P4) */}
      {view === "ascii" && <AsciiAvatar />}
      <div style={{ position: "absolute", inset: 0, background: "radial-gradient(ellipse at 50% 42%, #0a1018 0%, var(--bg) 70%)", zIndex: -1 }} />

      {/* mode toast */}
      {toast && (
        <div className="mono" style={{
          position: "absolute", top: 64, left: "50%", transform: "translateX(-50%)",
          fontSize: 10, letterSpacing: "0.2em", color: "var(--warn)",
          background: "var(--panel)", border: "1px solid var(--glass-border)",
          padding: "4px 10px", borderRadius: 4, zIndex: 25,
        }}>
          {toast}
        </div>
      )}

      {/* boot fade */}
      {!booted && (
        <div className="boot">
          <div className="head-font" style={{ fontSize: 22, letterSpacing: "0.5em", color: "var(--moonlight)" }}>
            HOLO-DECK
          </div>
          <div className="mono" style={{ fontSize: 10, color: "var(--text-dim)", letterSpacing: "0.3em" }}>
            {online ? "ENGINE LINK ESTABLISHED" : "ENGINE OFFLINE — RENDERING OBSERVER MODE"}
          </div>
        </div>
      )}

      {/* HUD */}
      <div className="hud">
        <div className="hud-row">
          <Vitals />
          <PersonaNameplate />
          <WakeMeter />
        </div>
        <div className="hud-row" style={{ flex: 1, alignItems: "stretch" }}>
          <EventTicker />
          <div style={{ display: "flex", flexDirection: "column", gap: 10, alignItems: "flex-end" }}>
            <Latency />
            <Transcript />
          </div>
        </div>
        <div className="hud-row" style={{ justifyContent: "center" }}>
          <div className="mono" style={{ fontSize: 9, color: "var(--text-dim)", letterSpacing: "0.25em" }}>
            READ-ONLY ENGINE CLIENT · SSE :8771 {online ? "· LIVE" : "· DISCONNECTED"} · V HOLO / A ASCII · {fps} FPS
          </div>
        </div>
      </div>

      {/* scanlines + vignette */}
      <div className="fx-overlay" />
    </div>
  );
}
