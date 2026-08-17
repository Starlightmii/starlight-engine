/**
 * ProjectionCone — the "hologram projector" base: faint cone of light from
 * the hex-grid floor up to the core. Sells the hologram-projection fiction.
 * 1 draw call, additive, very low opacity.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

export default function ProjectionCone() {
  const mat = useRef<THREE.MeshBasicMaterial>(null);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));

  const geom = useMemo(() => {
    // open cone: narrow at core (top, y=0), wide at floor (y=-2.6)
    const g = new THREE.CylinderGeometry(0.55, 2.4, 2.6, 32, 1, true);
    g.translate(0, -1.3, 0); // top at y=0 (core), bottom at y=-2.6 (floor)
    return g;
  }, []);

  useFrame((state, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    if (mat.current) {
      colorTarget.current.set(tok.primary);
      mat.current.color.lerp(colorTarget.current, Math.min(1, delta * 10));
      // flicker very subtly — projector lamp feel
      const flicker = 0.05 + 0.012 * Math.sin(state.clock.elapsedTime * 7.3);
      const targetOp = s.mode === "idle" ? flicker * 0.7 : flicker;
      mat.current.opacity = THREE.MathUtils.lerp(mat.current.opacity, targetOp, 0.1);
    }
  });

  return (
    <mesh geometry={geom}>
      <meshBasicMaterial
        ref={mat}
        color="#C4B5FD"
        transparent
        opacity={0.05}
        side={THREE.DoubleSide}
        blending={THREE.AdditiveBlending}
        depthWrite={false}
      />
    </mesh>
  );
}
