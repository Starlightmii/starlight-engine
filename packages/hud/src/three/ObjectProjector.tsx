/**
 * P33 — OBJECT PROJECTOR v2 (diamond engine).
 *
 * Objects are no longer looked up in a stored list of 24 models. The shape
 * grammar (src/three/shapeGrammar.ts) CONSTRUCTS any noun in real time:
 *
 *   noun → seed → deterministic RNG → archetype DNA + seeded mutation
 *        → parts list → each part flies in one by one (Jarvis assembly)
 *
 * Known nouns read clearly (car, cat, heart…) with seeded variation; unknown
 * nouns ("dragon", "satellite", anything typed in the picker) get pure
 * generative construction. Persona-colored wireframe, rotates, bobs, then
 * dissolves after ~20s. In ASCII mode the diamond sampler rasterizes the
 * live construction into real-time ASCII.
 */
import { useEffect, useMemo, useRef } from "react";
import { useFrame } from "@react-three/fiber";
import * as THREE from "three";
import { useHolo } from "../store/holo";
import { PERSONA_THEME } from "./Core";
import { construct, type Part } from "./shapeGrammar";

const LIFETIME_MS = 20000; // auto-dissolve after 20s
const FADE_MS = 1500;
const ASSEMBLY_STAGGER_MS = 130; // delay between parts flying in
const ASSEMBLY_FLY_MS = 620;     // one part's fly-in duration

function disposeTree(obj: THREE.Object3D) {
  obj.traverse((o) => {
    const any = o as unknown as { geometry?: THREE.BufferGeometry; material?: THREE.Material };
    if (any.geometry) any.geometry.dispose();
    if (any.material) any.material.dispose();
  });
}

interface LivePart {
  mesh: THREE.LineSegments;
  home: THREE.Vector3;
  from: THREE.Vector3;
  order: number;
  baseOp: number;
  baseScale: THREE.Vector3;
  spin?: Part["spin"];
}

export default function ObjectProjector() {
  const projected = useHolo((s) => s.projected);
  const persona = useHolo((s) => s.persona);
  const groupRef = useRef<THREE.Group>(null);
  const partsRef = useRef<LivePart[]>([]);
  const bornAt = useRef(0);
  const dismissed = useRef(false);

  const color = PERSONA_THEME[persona].primary;
  const id = projected?.id ?? null;
  const seed = projected?.seed;

  // ── construct the object live from the grammar ──────────────────────────
  const built = useMemo(() => {
    if (!id) return null;
    return construct(id, seed);
  }, [id, seed]);

  // ── (re)mount: build line meshes, arm the assembly animation ────────────
  useEffect(() => {
    const g = groupRef.current;
    if (!g) return;
    while (g.children.length) {
      const child = g.children[0];
      g.remove(child);
      disposeTree(child);
    }
    partsRef.current = [];
    dismissed.current = false;

    if (built) {
      const rng = (() => {
        // deterministic scatter for fly-in origins, seeded like the build
        let a = (built.seed ^ 0x9e3779b9) >>> 0;
        return () => {
          a |= 0; a = (a + 0x6d2b79f5) | 0;
          let t = Math.imul(a ^ (a >>> 15), 1 | a);
          t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
          return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
        };
      })();

      for (const p of built.parts) {
        const edges = new THREE.EdgesGeometry(p.geo, 12);
        p.geo.dispose(); // edges copied the data; drop the source
        const mat = new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0 });
        const mesh = new THREE.LineSegments(edges, mat);
        mesh.position.set(...p.pos);
        mesh.rotation.set(...p.rot);
        mesh.scale.set(...p.scale);
        g.add(mesh);

        const home = new THREE.Vector3(...p.pos);
        // fly in from a scattered point above/around the assembly zone
        const from = new THREE.Vector3(
          home.x + (rng() - 0.5) * 5,
          home.y + 2.2 + rng() * 2.5,
          home.z + (rng() - 0.5) * 5
        );
        partsRef.current.push({ mesh, home, from, order: p.order, baseOp: p.opacity, baseScale: new THREE.Vector3(...p.scale), spin: p.spin });
      }
      bornAt.current = performance.now();
      g.visible = true;
    } else {
      g.visible = false;
    }
  }, [built, color]);

  // dispose on unmount
  useEffect(() => () => {
    const g = groupRef.current;
    if (g) { while (g.children.length) { const c = g.children[0]; g.remove(c); disposeTree(c); } }
  }, []);

  useFrame((state) => {
    const g = groupRef.current;
    if (!g || !g.visible || !built) return;
    const t = state.clock.elapsedTime;
    const age = performance.now() - bornAt.current;

    // ── staggered assembly: each part flies home in turn ──────────────────
    let assembled = 0;
    for (const lp of partsRef.current) {
      const start = lp.order * ASSEMBLY_STAGGER_MS;
      const k = Math.max(0, Math.min(1, (age - start) / ASSEMBLY_FLY_MS));
      if (k >= 1) {
        assembled++;
        lp.mesh.position.copy(lp.home);
      } else {
        const e = 1 - Math.pow(1 - k, 3); // easeOutCubic
        lp.mesh.position.lerpVectors(lp.from, lp.home, e);
      }
      // per-part spin (propellers, rings, clock hands)
      if (lp.spin && k >= 1) {
        lp.mesh.rotation[lp.spin.axis] += lp.spin.speed * 0.016;
      }
      // P38: living BREATH — each part pulses subtly (phase differs by part
      // order), so the assembled object is alive, not a frozen wireframe
      if (k >= 1) {
        const ph = lp.order * 0.9 + t * 1.4;
        const pulse = 1 + Math.sin(ph) * 0.05 + Math.sin(ph * 1.7 + 1.2) * 0.03;
        lp.mesh.scale.copy(lp.baseScale).multiplyScalar(pulse);
      }
      const m = lp.mesh.material as THREE.LineBasicMaterial;
      m.opacity = lp.baseOp * k; // fade in as it arrives
    }

    // whole-group scale: elastic pop once most parts are home
    const total = Math.max(1, partsRef.current.length);
    const mt = Math.min(1, assembled / total + age / 2500);
    const back = 1 + 2.7 * Math.pow(mt - 1, 3) + 1.7 * Math.pow(mt - 1, 2);
    let scale = Math.max(0.001, back);

    // slow rotation + gentle bob — the hologram feel
    g.rotation.y = t * 0.5;
    g.position.y = 0.15 + Math.sin(t * 1.2) * 0.08;

    // ── auto-dissolve ─────────────────────────────────────────────────────
    let opacity = 1;
    if (age > LIFETIME_MS - FADE_MS) {
      opacity = Math.max(0, 1 - (age - (LIFETIME_MS - FADE_MS)) / FADE_MS);
      scale *= Math.max(0.001, opacity);
      if (age > LIFETIME_MS && !dismissed.current) {
        dismissed.current = true;
        useHolo.getState().clearObject();
      }
    }
    g.scale.setScalar(scale * 1.15);

    if (opacity < 1) {
      for (const lp of partsRef.current) {
        const m = lp.mesh.material as THREE.LineBasicMaterial;
        m.opacity = lp.baseOp * opacity;
      }
    }
  });

  return <group ref={groupRef} visible={false} />;
}
