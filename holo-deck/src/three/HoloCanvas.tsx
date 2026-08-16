/**
 * HoloCanvas — the 3D scene root (§4, §8).
 * dpr ≤ 1.5 · no shadows · frameloop="demand" after 30s idle · mouse parallax ·
 * dolly-in 5% on thinking · faint cyan hex-grid plane.
 */
import { Suspense, useEffect, useMemo, useRef } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine } from "../store/useEngine";
import Core from "./Core";
import Rings from "./Rings";
import WireShell from "./WireShell";
import ArcSegments from "./ArcSegments";
import DataOrbiters from "./DataOrbiters";
import ProjectionCone from "./ProjectionCone";
import ParticleField from "./ParticleField";
import WaveformRing from "./WaveformRing";
import MicRipples from "./MicRipples";
import Shockwave from "./Shockwave";

/** Faint cyan hex-grid plane — 1 draw call (line segments). */
function HexGrid() {
  const geom = useMemo(() => {
    const pts: number[] = [];
    const size = 0.9;
    const rows = 9;
    const cols = 14;
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        const cx = (c - cols / 2) * size * 1.74 + (r % 2 ? size * 0.87 : 0);
        const cz = (r - rows / 2) * size * 1.5;
        for (let i = 0; i < 6; i++) {
          const a1 = (i / 6) * Math.PI * 2 + Math.PI / 6;
          const a2 = ((i + 1) / 6) * Math.PI * 2 + Math.PI / 6;
          pts.push(cx + Math.cos(a1) * size, 0, cz + Math.sin(a1) * size);
          pts.push(cx + Math.cos(a2) * size, 0, cz + Math.sin(a2) * size);
        }
      }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
    return g;
  }, []);

  return (
    <lineSegments geometry={geom} position={[0, -2.6, 0]} rotation={[0, 0, 0]}>
      <lineBasicMaterial
        color="#164e63"
        transparent
        opacity={0.22}
        blending={THREE.AdditiveBlending}
        depthWrite={false}
      />
    </lineSegments>
  );
}

/** Camera rig: mouse parallax + thinking dolly-in. */
function CameraRig() {
  const { camera } = useThree();
  const mouse = useRef({ x: 0, y: 0 });

  useEffect(() => {
    const onMove = (e: MouseEvent) => {
      mouse.current.x = (e.clientX / window.innerWidth) * 2 - 1;
      mouse.current.y = (e.clientY / window.innerHeight) * 2 - 1;
    };
    window.addEventListener("mousemove", onMove);
    return () => window.removeEventListener("mousemove", onMove);
  }, []);

  useFrame(() => {
    const s = useEngine.getState();

    // subtle parallax
    const tx = mouse.current.x * 0.35;
    const ty = -mouse.current.y * 0.25;
    camera.position.x = THREE.MathUtils.lerp(camera.position.x, tx, 0.04);
    camera.position.y = THREE.MathUtils.lerp(camera.position.y, ty, 0.04);

    // dolly-in 5% while thinking
    const targetZ = s.mode === "thinking" ? 5.7 * 0.95 : 5.7;
    camera.position.z = THREE.MathUtils.lerp(camera.position.z, targetZ, 0.05);
    camera.lookAt(0, 0, 0);
  });

  return null;
}

/**
 * Idle frameloop governor (§0.3 GPU budget).
 * Canvas runs frameloop="demand" permanently; this component (inside Canvas)
 * drives rendering: while active it invalidates every frame (≈60fps), and
 * after IDLE_MS without voice activity or mouse motion it drops to a 2s
 * heartbeat (≈0.5fps) that keeps idle breathing alive. Any activity restores
 * full rate instantly.
 * (Previous version tracked a ref but never changed anything — the GPU
 * saving never actually happened.)
 */
const IDLE_MS = 30000;

function FrameloopGovernor() {
  const invalidate = useThree((s) => s.invalidate);
  const lastActivity = useRef(Date.now());
  const idle = useRef(false);

  useEffect(() => {
    const bump = () => {
      lastActivity.current = Date.now();
    };
    const onMove = () => bump();
    window.addEventListener("mousemove", onMove);
    // voice-pipeline activity: mode changes + audio level updates
    const unsub = useEngine.subscribe((s, prev) => {
      if (s.mode !== "idle" || s.audioLevel !== prev.audioLevel) bump();
    });
    const iv = setInterval(() => {
      const nowIdle = Date.now() - lastActivity.current > IDLE_MS;
      if (nowIdle !== idle.current) {
        idle.current = nowIdle;
        (window as unknown as Record<string, unknown>).__holoFrameloop = nowIdle
          ? "demand"
          : "always";
      }
    }, 1000);
    (window as unknown as Record<string, unknown>).__holoFrameloop = "always";
    return () => {
      window.removeEventListener("mousemove", onMove);
      unsub();
      clearInterval(iv);
    };
  }, []);

  // active: invalidate every frame. idle: heartbeat at 0.5fps.
  useFrame(() => {
    if (!idle.current) invalidate();
  });
  useEffect(() => {
    const iv = setInterval(() => {
      if (idle.current) invalidate();
    }, 2000);
    return () => clearInterval(iv);
  }, [invalidate]);

  return null;
}

/**
 * DPR governor (§0.3 "degrade automatically if over budget").
 * The auto-ASCII switch is the last resort (GPU>85% for 10s); this is the
 * middle gear: under sustained load (util>70% for 5s) drop pixel ratio
 * 1.5→1.0 (~55% fewer fragments), recover when cool (<50% for 5s).
 */
function DprGovernor() {
  const setDpr = useThree((s) => s.setDpr);
  const hotSince = useRef<number | null>(null);
  const coolSince = useRef<number | null>(null);
  const low = useRef(false);

  useEffect(() => {
    (window as unknown as Record<string, unknown>).__holoDpr = "1.5";
    const iv = setInterval(() => {
      const util = useEngine.getState().resources?.gpu?.util ?? 0;
      const now = Date.now();
      if (util > 70) {
        hotSince.current ??= now;
        coolSince.current = null;
        if (!low.current && now - hotSince.current > 5000) {
          low.current = true;
          setDpr(1);
          (window as unknown as Record<string, unknown>).__holoDpr = "1.0";
        }
      } else if (util < 50) {
        coolSince.current ??= now;
        hotSince.current = null;
        if (low.current && now - coolSince.current > 5000) {
          low.current = false;
          setDpr(1.5);
          (window as unknown as Record<string, unknown>).__holoDpr = "1.5";
        }
      } else {
        hotSince.current = null;
        coolSince.current = null;
      }
    }, 1000);
    return () => clearInterval(iv);
  }, [setDpr]);

  return null;
}

export default function HoloCanvas({ dimmed = false }: { dimmed?: boolean }) {
  return (
    <Canvas
      dpr={[1, 1.5]}
      gl={{
        antialias: false,
        powerPreference: "low-power",
        alpha: true,
      }}
      camera={{ position: [0, 0, 5.7], fov: 50 }}
      style={{
        position: "absolute",
        inset: 0,
        opacity: dimmed ? 0.25 : 1,
        transition: "opacity 400ms ease",
      }}
      frameloop="demand"
    >
      <Suspense fallback={null}>
        <FrameloopGovernor />
        <DprGovernor />
        <CameraRig />
        <Core />
        <WireShell />
        <Rings />
        <ArcSegments />
        <DataOrbiters />
        <WaveformRing />
        <MicRipples />
        <Shockwave />
        <ParticleField />
        <ProjectionCone />
        <HexGrid />
      </Suspense>
    </Canvas>
  );
}
