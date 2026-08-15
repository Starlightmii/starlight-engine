/**
 * ParticleField — 1500-star static starfield + slow drift, 1 draw call (§3/§4).
 * Additive-blended points = fake glow, no bloom pass.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

const COUNT = 1500;

export default function ParticleField() {
  const pts = useRef<THREE.Points>(null);
  const mat = useRef<THREE.PointsMaterial>(null);
  const colorTarget = useRef(new THREE.Color("#8B5CF6"));

  const positions = useMemo(() => {
    const arr = new Float32Array(COUNT * 3);
    for (let i = 0; i < COUNT; i++) {
      // shell distribution — denser far away, clear center for the core
      const r = 6 + Math.pow(Math.random(), 0.6) * 22;
      const theta = Math.random() * Math.PI * 2;
      const phi = Math.acos(2 * Math.random() - 1);
      arr[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      arr[i * 3 + 1] = r * Math.sin(phi) * Math.sin(theta) * 0.6; // flatten slightly
      arr[i * 3 + 2] = r * Math.cos(phi);
    }
    return arr;
  }, []);

  useFrame((state, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    if (pts.current) {
      pts.current.rotation.y += delta * 0.008; // slow drift
    }
    if (mat.current) {
      colorTarget.current.set(tok.secondary);
      mat.current.color.lerp(colorTarget.current, Math.min(1, delta * 8));
      // faint twinkle via global opacity
      mat.current.opacity = 0.5 + 0.12 * Math.sin(state.clock.elapsedTime * 0.7);
    }
  });

  return (
    <points ref={pts}>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
      </bufferGeometry>
      <pointsMaterial
        ref={mat}
        size={0.045}
        color="#8B5CF6"
        transparent
        opacity={0.55}
        sizeAttenuation
        blending={THREE.AdditiveBlending}
        depthWrite={false}
      />
    </points>
  );
}
