/**
 * WaveformRing — 96 radial bars around core (§4).
 * Heights from 64-sample audio_level history + seeded noise.
 * Only alive during talking; decays to idle breathing after TTSFinished.
 * 1 draw call (instanced boxes).
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

const BARS = 96;
const RADIUS = 2.6;

// deterministic seeded noise per bar
function seeded(i: number, t: number): number {
  return 0.5 + 0.5 * Math.sin(i * 12.9898 + t * 2.1) * Math.sin(i * 0.7 + t * 0.9);
}

export default function WaveformRing() {
  const inst = useRef<THREE.InstancedMesh>(null);
  const dummy = useMemo(() => new THREE.Object3D(), []);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));
  const energy = useRef(0); // 0..1 — fades in on talking, decays after

  useFrame((state, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    const t = state.clock.elapsedTime;
    if (!inst.current) return;

    // alive only while talking; smooth decay otherwise
    const target = s.mode === "talking" ? 1 : 0;
    energy.current = THREE.MathUtils.lerp(energy.current, target, target ? 0.15 : 0.04);

    colorTarget.current.set(tok.primary);
    (inst.current.material as THREE.MeshBasicMaterial).color.lerp(
      colorTarget.current,
      Math.min(1, delta * 10)
    );
    (inst.current.material as THREE.MeshBasicMaterial).opacity = 0.75 * energy.current + 0.05;

    const hist = s.audioHistory; // 64 samples
    for (let i = 0; i < BARS; i++) {
      const a = (i / BARS) * Math.PI * 2;
      // map bar → history sample (wrap), blend with seeded noise
      const sample = hist[i % hist.length] ?? 0;
      const n = seeded(i, t);
      const h =
        energy.current * (0.08 + sample * 0.9 + n * 0.25 * energy.current) +
        0.03; // tiny idle stub
      dummy.position.set(Math.cos(a) * RADIUS, 0, Math.sin(a) * RADIUS);
      dummy.scale.set(1, Math.max(0.02, h * 3.2), 1);
      dummy.lookAt(0, 0, 0);
      dummy.updateMatrix();
      inst.current.setMatrixAt(i, dummy.matrix);
    }
    inst.current.instanceMatrix.needsUpdate = true;
  });

  return (
    <instancedMesh ref={inst} args={[undefined, undefined, BARS]} rotation={[Math.PI / 2, 0, 0]}>
      <boxGeometry args={[0.035, 0.3, 0.035]} />
      <meshBasicMaterial
        color="#C4B5FD"
        transparent
        opacity={0.05}
        blending={THREE.AdditiveBlending}
        depthWrite={false}
      />
    </instancedMesh>
  );
}
