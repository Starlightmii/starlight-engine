/**
 * WEBCAM PIP (P8d §7.3) — corner cam with the 21-landmark skeleton overlay,
 * gesture name + confidence. Exactly what the model sees; nothing uploaded.
 */
import { useEffect, useRef, useState } from "react";
import {
  useGesture, startConductor, stopConductor, getLandmarks,
  type Hand,
} from "./gesture";

// hand skeleton connections (MediaPipe topology)
const CONNECTIONS: Array<[number, number]> = [
  [0, 1], [1, 2], [2, 3], [3, 4],        // thumb
  [0, 5], [5, 6], [6, 7], [7, 8],        // index
  [0, 9], [9, 10], [10, 11], [11, 12],   // middle
  [0, 13], [13, 14], [14, 15], [15, 16], // ring
  [0, 17], [17, 18], [18, 19], [19, 20], // pinky
];

export function WebcamPip() {
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [open, setOpen] = useState(false);
  const state = useGesture((s) => s.state);
  const setG = useGesture((s) => s.set);

  // skeleton overlay @ ~30fps on its own timer (never the render rAF)
  useEffect(() => {
    if (!open) return;
    const t = window.setInterval(() => {
      const lm = getLandmarks();
      const c = canvasRef.current;
      const v = videoRef.current;
      if (!c || !v) return;
      if (c.width !== v.videoWidth && v.videoWidth) { c.width = v.videoWidth; c.height = v.videoHeight; }
      const ctx = c.getContext("2d");
      if (!ctx) return;
      ctx.clearRect(0, 0, c.width, c.height);
      if (!lm) return;
      for (const h of lm.hands as Hand[]) {
        // connections
        ctx.strokeStyle = "rgba(196,181,253,0.75)";
        ctx.lineWidth = 2;
        for (const [a, b] of CONNECTIONS) {
          const p1 = h.landmarks[a], p2 = h.landmarks[b];
          ctx.beginPath();
          ctx.moveTo(p1.x * c.width, p1.y * c.height);
          ctx.lineTo(p2.x * c.width, p2.y * c.height);
          ctx.stroke();
        }
        // joint dots (tips brighter)
        h.landmarks.forEach((p, i) => {
          const isTip = [4, 8, 12, 16, 20, 0].includes(i);
          ctx.fillStyle = isTip ? "#34D399" : "rgba(184,230,217,0.8)";
          ctx.beginPath();
          ctx.arc(p.x * c.width, p.y * c.height, isTip ? 3.4 : 2.2, 0, Math.PI * 2);
          ctx.fill();
        });
      }
    }, 33);
    return () => window.clearInterval(t);
  }, [open]);

  const toggle = async () => {
    if (open) {
      stopConductor();
      setOpen(false);
    } else {
      setOpen(true);
      if (videoRef.current) await startConductor(videoRef.current);
    }
  };

  return (
    <div style={{ position: "absolute", right: 14, bottom: 14, zIndex: 30, pointerEvents: "auto", maxWidth: "calc(100vw - 28px)" }}>
      {/* GESTURE panel */}
      <div className="panel mono" style={{ marginBottom: 8, minWidth: 0, width: 170, maxWidth: "calc(100vw - 28px)", textAlign: "left" }}>
        <div className="panel-title">Gesture Conductor</div>
        <div style={{ fontSize: 10, display: "flex", justifyContent: "space-between" }}>
          <span style={{ color: state.camStatus === "live" ? "var(--ok)" : state.camStatus === "no-cam" ? "var(--alert)" : "var(--text-dim)" }}>
            CAM {state.camStatus.toUpperCase()}
          </span>
          <span style={{ color: "var(--text-dim)" }}>{state.lastMs > 0 ? `${state.lastMs}ms` : ""}</span>
        </div>
        <div style={{ fontSize: 12, color: "var(--moonlight)", marginTop: 2, letterSpacing: "0.1em" }}>
          {state.gesture}{state.conf > 0 ? ` ${(state.conf * 100) | 0}%` : ""}
        </div>
        <button className="mono" onClick={toggle}
          style={{
            marginTop: 6, width: "100%", cursor: "pointer", fontSize: 9,
            padding: "3px 0", letterSpacing: "0.14em", borderRadius: 3,
            background: open ? "rgba(239,68,68,0.15)" : "rgba(196,181,253,0.15)",
            color: open ? "var(--alert)" : "var(--moonlight)",
            border: `1px solid ${open ? "var(--alert)" : "var(--moonlight)"}`,
          }}>
          {open ? "STOP CONDUCTOR [C]" : "START CONDUCTOR [C]"}
        </button>
      </div>

      {/* the pip: video ALWAYS mounted (key C needs it); visible only when open */}
      <div className="panel" style={{ padding: 4, position: "relative", width: 168, height: 128, display: open ? "block" : "none" }}>
        <video ref={videoRef} playsInline muted
          style={{ width: "100%", height: "100%", objectFit: "cover", borderRadius: 3, opacity: 0.85 }} />
          <canvas ref={canvasRef}
            style={{ position: "absolute", inset: 4, width: "calc(100% - 8px)", height: "calc(100% - 8px)", pointerEvents: "none" }} />
          {state.camStatus === "no-cam" && (
            <div className="mono" style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 9, color: "var(--alert)", background: "rgba(5,7,10,0.7)", borderRadius: 3 }}>
              NO CAM — MOUSE ALWAYS WORKS
            </div>
          )}
          {state.camStatus === "requesting" && (
            <div className="mono" style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 9, color: "var(--warn)", background: "rgba(5,7,10,0.7)", borderRadius: 3 }}>
              REQUESTING CAMERA…
            </div>
          )}
      </div>
    </div>
  );
}
