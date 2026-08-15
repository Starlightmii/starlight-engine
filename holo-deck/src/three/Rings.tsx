/**
 * Rings — 3 line-rings, different radii/axes/speeds (§4).
 * Speed multiplier by avatar mode: idle .2 / listening .6 / thinking 1.6 / talking 1.0.
 * 3 draw calls.
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

function makeRingGeometry(radius: number, segments = 128): THREE.BufferGeometry {
  const pts: THREE.Vector3[] = [];
  for (let i = 0; i <= segments; i++) {
    const a = (i / segments) * Math.PI * 2;
    pts.push(new THREE.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius));
  }
  return new THREE.BufferGeometry().setFromPoints(pts);
}

const RING_DEFS = [
  { radius: 1.55, axis: new THREE.Euler(1.35, 0, 0.3), speed: 0.5, opacity: 0.5 },
  { radius: 1.85, axis: new THREE.Euler(0.4, 0.6, 1.2), speed: -0.34, opacity: 0.35 },
  { radius: 2.2, axis: new THREE.Euler(1.9, 0.2, 0.8), speed: 0.22, opacity: 0.25 },
];

export default function Rings() {
  const groups = useRef<(THREE.Group | null)[]>([]);
  const mats = useRef<(THREE.LineBasicMaterial | null)[]>([]);
  const geoms = useMemo(() => RING_DEFS.map((d) => makeRingGeometry(d.radius)), []);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));

  useFrame((_, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    const modeMul = { idle: 0.2, listening: 0.6, thinking: 1.6, talking: 1.0 }[s.mode];
    colorTarget.current.set(tok.primary);

    RING_DEFS.forEach((d, i) => {
      const g = groups.current[i];
      const m = mats.current[i];
      if (g) {
        g.rotation.y += delta * d.speed * modeMul * tok.motionScale * 2.2;
        g.rotation.x += delta * d.speed * 0.3 * modeMul;
      }
      if (m) {
        m.color.lerp(colorTarget.current, Math.min(1, delta * 10));
        const targetOp = d.opacity * (s.mode === "idle" ? 0.55 : 1.0);
        m.opacity = THREE.MathUtils.lerp(m.opacity, targetOp, 0.1);
      }
    });
  });

  return (
    <>
      {RING_DEFS.map((d, i) => (
        <group
          key={i}
          rotation={d.axis}
          ref={(el) => {
            groups.current[i] = el;
          }}
        >
          <lineLoop geometry={geoms[i]}>
            <lineBasicMaterial
              ref={(el) => {
                mats.current[i] = el;
              }}
              color="#C4B5FD"
              transparent
              opacity={d.opacity}
              blending={THREE.AdditiveBlending}
              depthWrite={false}
            />
          </lineLoop>
        </group>
      ))}
    </>
  );
}
