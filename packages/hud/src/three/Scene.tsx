/**
 * Scene — R3F Canvas wrapper (§3 PERF):
 *  - dpr cap 1.5, NO bloom/postprocessing
 *  - pause rendering when document.hidden
 *  - avg fps < 24 for 5s → auto ascii mode
 */
import { useEffect, useMemo, useRef } from "react";
import { Canvas, useFrame } from "@react-three/fiber";
import { useHolo, QUALITY_ORDER, QUALITY_SCALE } from "../store/holo";
import Core from "./Core";
import { Rings, WaveformRing, MicRipples } from "./Rings";
import { Starfield, Aura } from "./Ambient";
import GlyphParticles from "./GlyphParticles";
import MoodBackdrop from "./MoodBackdrop";
import ObjectProjector from "./ObjectProjector";

function PerfMonitor() {
  const frames = useRef(0);
  const acc = useRef(0);
  const lowSince = useRef<number | null>(null);
  const qLowSince = useRef<number | null>(null);
  const highSince = useRef<number | null>(null);
  // ?noauto=1 — disable the auto-ascii fallback (headless testing, low-power
  // machines that prefer the 3D scene even at low fps)
  const noAuto = useMemo(
    () => typeof window !== "undefined" && new URLSearchParams(window.location.search).has("noauto"),
    []
  );

  useFrame((state, delta) => {
    frames.current++;
    acc.current += delta;
    if (acc.current >= 1) {
      const fps = frames.current / acc.current;
      // AUDIT §37 — FPS needs context: average frame time in ms
      // AUDIT §73 — live entity counts from the renderer itself:
      // points (particles), triangles (geometry), draw calls
      const info = state.gl.info.render;
      useHolo.getState().setFps(Math.round(fps), Math.round((acc.current / frames.current) * 10000) / 10, {
        points: info.points, tris: info.triangles, calls: info.calls,
      });
      frames.current = 0;
      acc.current = 0;

      // auto ascii fallback: avg fps < 24 sustained 5s
      const s = useHolo.getState();
      if (fps < 24) {
        if (lowSince.current === null) lowSince.current = performance.now();
        else if (!noAuto && performance.now() - lowSince.current > 5000 && s.uiMode === "holo" && !s.autoAscii) {
          useHolo.setState({ uiMode: "ascii", autoAscii: true });
        }
      } else {
        lowSince.current = null;
      }

      // AUDIT §38 — AUTO quality governor. Step ONE tier at a time:
      // down after 4s sustained <30fps, up after 8s sustained >50fps
      // (asymmetric so it doesn't oscillate). Manual quality pins the tier.
      if (s.quality === "auto") {
        const idx = QUALITY_ORDER.indexOf(s.qualityTier);
        const now = performance.now();
        if (fps < 30) {
          highSince.current = null;
          if (qLowSince.current === null) qLowSince.current = now;
          else if (now - qLowSince.current > 4000 && idx > 0) {
            useHolo.setState({ qualityTier: QUALITY_ORDER[idx - 1] });
            qLowSince.current = null;
          }
        } else if (fps > 50) {
          qLowSince.current = null;
          if (highSince.current === null) highSince.current = now;
          else if (now - highSince.current > 8000 && idx < QUALITY_ORDER.length - 1) {
            useHolo.setState({ qualityTier: QUALITY_ORDER[idx + 1] });
            highSince.current = null;
          }
        } else {
          qLowSince.current = null;
          highSince.current = null;
        }
      }
    }
  });
  return null;
}

// ─── ParallaxRig: camera subtly tracks the cursor → hologram leans toward you
// The classic "alive" depth cue. Small amplitude, heavy smoothing — feels like
// the hologram is aware of you, not a screensaver.
function ParallaxRig() {
  useFrame((state, delta) => {
    const { pointer, camera } = state;
    const k = Math.min(1, delta * 2.5); // slow, weighty follow
    camera.position.x += (pointer.x * 0.5 - camera.position.x) * k;
    camera.position.y += (pointer.y * 0.35 - camera.position.y) * k;
    camera.lookAt(0, 0, 0);
  });
  return null;
}

export default function Scene() {
  const canvasWrap = useRef<HTMLDivElement>(null);
  const uiMode = useHolo((s) => s.uiMode);
  const persona = useHolo((s) => s.persona);
  const zen = useHolo((s) => s.zen);
  // AUDIT §38 — render resolution follows the quality tier (AUTO or pinned)
  const qualityTier = useHolo((s) => s.qualityTier);
  const ascii = uiMode === "ascii";
  const covered = uiMode !== "holo"; // ascii samples the canvas; wave ignores it — hide both
  // BLUEPRINT #6 — while a switch AWAY from holo is dissolving, uiMode is
  // still "holo" (the swap happens after the fade). Tag the canvas .mode-out
  // so it dissolves instead of being yanked the instant the mode flips.
  const transition = useHolo((s) => s.transition);
  const dissolvingOut = transition?.phase === "dissolve" && transition.from === "holo";

  // pause rendering when tab hidden — R3F frameloop="always" keeps running,
  // so we toggle frameloop via a state flag driven by visibility.
  useEffect(() => {
    const onVis = () => {
      // force a re-render by touching the store (cheap) — Canvas stays mounted
      useHolo.setState({});
    };
    document.addEventListener("visibilitychange", onVis);
    return () => document.removeEventListener("visibilitychange", onVis);
  }, []);

  const hidden = typeof document !== "undefined" && document.hidden;

  return (
    <div
      ref={canvasWrap}
      data-holo-scene
      role="img"
      aria-label={`hologram of ${persona === "zero_two" ? "Zero Two" : "Moonlight"} in ${uiMode} mode`}
      // AUDIT §41 — returning to holo dissolves in like every other mode
      // switch (the Canvas remounts on key change anyway).
      // BLUEPRINT #6 — leaving holo dissolves OUT first (300ms) before the
      // swap; the incoming renderer then reforms on top.
      key={uiMode}
      className={dissolvingOut ? "mode-out" : covered ? undefined : "mode-in"}
      // BLUEPRINT #5 — the visual core owns everything ABOVE the composer
      // band; it no longer renders underneath the input. Zen reclaims the
      // full frame (no chrome, no band).
      style={{ position: "absolute", top: 0, left: 0, right: 0, bottom: zen ? 0 : "var(--input-band-h)", zIndex: 1 }}
    >
      <Canvas
        frameloop={hidden ? "demand" : "always"}
        dpr={[1, QUALITY_SCALE[qualityTier].dpr]}
        gl={{ antialias: true, alpha: true, powerPreference: "high-performance", preserveDrawingBuffer: covered }}
        camera={{ position: [0, 0, 5.6], fov: 45 }}
        // in ascii/wave mode the raw canvas is hidden (ascii uses it as sampling source)
        style={covered ? { opacity: 0 } : undefined}
      >
        <color attach="background" args={["#05070A"]} />
        <MoodBackdrop />
        <Starfield />
        <Aura />
        <Core />
        <Rings />
        <WaveformRing />
        <MicRipples />
        <GlyphParticles />
        <ObjectProjector />
        <PerfMonitor />
        <ParallaxRig />
      </Canvas>
    </div>
  );
}
