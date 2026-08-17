/**
 * Shockwave — red expanding ring + core jolt on UserInterrupted (§4, §7).
 * Rings stall 300ms handled by mode→listening transition; jolt applied here.
 * 1 draw call.
 */
import { useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine } from "../store/useEngine";

export default function Shockwave() {
  const mesh = useRef<THREE.Mesh>(null);
  const firedAt = useRef(0);
  const lastTs = useRef(0);

  useFrame((state, delta) => {
    const s = useEngine.getState();
    if (s.interruptTs !== lastTs.current) {
      lastTs.current = s.interruptTs;
      firedAt.current = state.clock.elapsedTime;
    }
    if (!mesh.current) return;

    const t = state.clock.elapsedTime - firedAt.current;
    const mat = mesh.current.material as THREE.MeshBasicMaterial;
    if (firedAt.current === 0 || t > 1.2) {
      mat.opacity = Math.max(0, mat.opacity - delta * 4);
      return;
    }
    const scale = 0.5 + t * 6.5;
    mesh.current.scale.setScalar(scale);
    mat.opacity = Math.max(0, 0.85 * (1 - t / 1.2));

    // core jolt — kick the camera slightly (scene-level shake)
    if (t < 0.3) {
      const j = (0.3 - t) * 0.25;
      state.camera.position.x += (Math.random() - 0.5) * j;
      state.camera.position.y += (Math.random() - 0.5) * j;
    }
  });

  return (
    <mesh ref={mesh} rotation={[-Math.PI / 2, 0, 0]}>
      <ringGeometry args={[0.94, 1, 64]} />
      <meshBasicMaterial
        color="#EF4444"
        transparent
        opacity={0}
        side={THREE.DoubleSide}
        blending={THREE.AdditiveBlending}
        depthWrite={false}
      />
    </mesh>
  );
}
