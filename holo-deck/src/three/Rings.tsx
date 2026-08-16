/**
 * Rings — 3 concentric tilted rings, different speeds + tick marks (§2).
 * Speed multiplier by avatar mode: idle .2 / listening .6 / thinking 1.6 / talking 1.0.
 * 6 draw calls (3 rings + 3 tick sets).
 */
import { useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useEngine, PERSONA_TOKENS } from "../store/useEngine";

function makeRingGeometry(radius: number, segments = 160): THREE.BufferGeometry {
  const pts: THREE.Vector3[] = [];
  for (let i = 0; i <= segments; i++) {
    const a = (i / segments) * Math.PI * 2;
    pts.push(new THREE.Vector3(Math.cos(a) * radius, 0, Math.sin(a) * radius));
  }
  return new THREE.BufferGeometry().setFromPoints(pts);
}

/** tick marks: short radial dashes around a ring */
function makeTickGeometry(radius: number, count: number, len = 0.06): THREE.BufferGeometry {
  const pts: number[] = [];
  for (let i = 0; i < count; i++) {
    const a = (i / count) * Math.PI * 2;
    const c = Math.cos(a);
    const s = Math.sin(a);
    const major = i % 8 === 0;
    const l = major ? len * 2 : len;
    pts.push(c * (radius - l), 0, s * (radius - l));
    pts.push(c * (radius + l), 0, s * (radius + l));
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
  return g;
}

const RING_DEFS = [
  { radius: 1.55, axis: new THREE.Euler(1.35, 0, 0.3), speed: 0.5, opacity: 0.5, ticks: 48 },
  { radius: 1.85, axis: new THREE.Euler(0.4, 0.6, 1.2), speed: -0.34, opacity: 0.35, ticks: 64 },
  { radius: 2.2, axis: new THREE.Euler(1.9, 0.2, 0.8), speed: 0.22, opacity: 0.25, ticks: 80 },
];

export default function Rings() {
  const groups = useRef<(THREE.Group | null)[]>([]);
  const mats = useRef<(THREE.LineBasicMaterial | null)[]>([]);
  const tickMats = useRef<(THREE.LineBasicMaterial | null)[]>([]);
  const geoms = useMemo(() => RING_DEFS.map((d) => makeRingGeometry(d.radius)), []);
  const tickGeoms = useMemo(() => RING_DEFS.map((d) => makeTickGeometry(d.radius, d.ticks)), []);
  const colorTarget = useRef(new THREE.Color("#C4B5FD"));

  useFrame((_, delta) => {
    const s = useEngine.getState();
    const tok = PERSONA_TOKENS[s.persona];
    const modeMul = { idle: 0.2, listening: 0.6, thinking: 1.6, talking: 1.0 }[s.mode];
    colorTarget.current.set(tok.primary);

    RING_DEFS.forEach((d, i) => {
      const g = groups.current[i];
      const m = mats.current[i];
      const tm = tickMats.current[i];
      if (g) {
        g.rotation.y += delta * d.speed * modeMul * tok.motionScale * 2.2;
        g.rotation.x += delta * d.speed * 0.3 * modeMul;
      }
      if (m) {
        m.color.lerp(colorTarget.current, Math.min(1, delta * 10));
        const targetOp = d.opacity * (s.mode === "idle" ? 0.55 : 1.0);
        m.opacity = THREE.MathUtils.lerp(m.opacity, targetOp, 0.1);
      }
      if (tm) {
        tm.color.lerp(colorTarget.current, Math.min(1, delta * 10));
        tm.opacity = THREE.MathUtils.lerp(tm.opacity, d.opacity * 0.8, 0.1);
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
          <lineSegments geometry={tickGeoms[i]}>
            <lineBasicMaterial
              ref={(el) => {
                tickMats.current[i] = el;
              }}
              color="#C4B5FD"
              transparent
              opacity={d.opacity * 0.8}
              blending={THREE.AdditiveBlending}
              depthWrite={false}
            />
          </lineSegments>
        </group>
      ))}
    </>
  );
}
