/**
 * WireShell — holographic cage: wireframe icosahedron around the core,
 * counter-rotating, persona-tinted. Classic hologram-projection look.
 * 1 draw call.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

export default function WireShell() {
  const mesh = useRef<THREE.Mesh>(null);
  const mat = useRef<THREE.MeshBasicMaterial>(null);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));

  const geom = useMemo(() => new THREE.IcosahedronGeometry(1.28, 1), []);

  useFrame((state, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    const t = state.clock.elapsedTime;

    if (mesh.current) {
      // counter-rotate vs core for parallax depth
      mesh.current.rotation.y -= delta * 0.07 * (1 + (s.mode === "thinking" ? 1.2 : 0));
      mesh.current.rotation.x = Math.sin(t * 0.11) * 0.15;
      // subtle scale breathing offset from core (out of phase)
      const sc = 1 + 0.02 * Math.sin(t * Math.PI * 2 * tok.breathHz + Math.PI);
      mesh.current.scale.setScalar(sc);
    }
    if (mat.current) {
      colorTarget.current.set(tok.primary);
      mat.current.color.lerp(colorTarget.current, Math.min(1, delta * 10));
      const targetOp = s.mode === "idle" ? 0.1 : 0.16;
      mat.current.opacity = THREE.MathUtils.lerp(mat.current.opacity, targetOp, 0.08);
    }
  });

  return (
    <mesh ref={mesh} geometry={geom}>
      <meshBasicMaterial
        ref={mat}
        wireframe
        color="#C4B5FD"
        transparent
        opacity={0.12}
        blending={THREE.AdditiveBlending}
        depthWrite={false}
      />
    </mesh>
  );
}
