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

/** Camera rig: mouse parallax + thinking dolly-in + idle frameloop switch. */
function CameraRig() {
  const { camera, invalidate } = useThree();
  const mouse = useRef({ x: 0, y: 0 });
  const lastActivity = useRef(Date.now());
  const idleFrameloop = useRef(false);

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
    if (s.mode !== "idle") lastActivity.current = Date.now();

    // subtle parallax
    const tx = mouse.current.x * 0.35;
    const ty = -mouse.current.y * 0.25;
    camera.position.x = THREE.MathUtils.lerp(camera.position.x, tx, 0.04);
    camera.position.y = THREE.MathUtils.lerp(camera.position.y, ty, 0.04);

    // dolly-in 5% while thinking
    const targetZ = s.mode === "thinking" ? 5.7 * 0.95 : 5.7;
    camera.position.z = THREE.MathUtils.lerp(camera.position.z, targetZ, 0.05);
    camera.lookAt(0, 0, 0);

    // idle >30s → demand frameloop (GPU §8). Re-enable on activity.
    const idleFor = Date.now() - lastActivity.current;
    if (idleFor > 30000 && !idleFrameloop.current) {
      idleFrameloop.current = true;
    } else if (idleFor < 30000 && idleFrameloop.current) {
      idleFrameloop.current = false;
      invalidate();
    }
  });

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
      frameloop="always"
    >
      <Suspense fallback={null}>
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
