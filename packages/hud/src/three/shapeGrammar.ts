/**
 * P33 — SHAPE GRAMMAR: objects built in real time, not looked up in a list.
 *
 * The old projector had 24 stored models. The diamond engine CONSTRUCTS:
 *
 *   noun → seed (string hash) → deterministic RNG
 *        → archetype DNA (category guess from the word) + seeded mutation
 *        → a parts list, each part a primitive with position/rotation/scale
 *        → staggered fly-in assembly (parts arrive one by one, Jarvis-style)
 *
 * Known nouns (car, cat, heart…) get a strong archetype so they read clearly,
 * plus seeded variation — so a "car" is never byte-identical twice across
 * sessions unless the seed says so. Unknown nouns ("dragon", "guitar",
 * "satellite"…) get pure generative construction from their letters: still a
 * coherent, symmetric, animated wireframe — built live, every time.
 */
import * as THREE from "three";

// ─── seeded RNG (mulberry32) ────────────────────────────────────────────────
export function hashSeed(s: string): number {
  let h = 2166136261 >>> 0;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return h >>> 0;
}
export function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

// ─── part spec: one primitive in the construction ───────────────────────────
export interface Part {
  geo: THREE.BufferGeometry;
  pos: [number, number, number];
  rot: [number, number, number];
  scale: [number, number, number];
  opacity: number;
  /** assembly order — parts fly in by this index */
  order: number;
  /** optional per-part animation: spin axis + speed */
  spin?: { axis: "x" | "y" | "z"; speed: number };
}

type Rng = () => number;
const rr = (rng: Rng, a: number, b: number) => a + rng() * (b - a);

// ─── archetype DNA: category priors keyed by noun ───────────────────────────
type Category = "vehicle" | "creature" | "plant" | "structure" | "celestial" | "symbol" | "tool" | "generic";

const CATEGORY_HINTS: Record<string, Category> = {
  car: "vehicle", truck: "vehicle", bus: "vehicle", train: "vehicle", plane: "vehicle",
  jet: "vehicle", ship: "vehicle", boat: "vehicle", bike: "vehicle", rocket: "vehicle",
  ufo: "vehicle", helicopter: "vehicle", submarine: "vehicle",
  cat: "creature", dog: "creature", bird: "creature", fish: "creature", dragon: "creature",
  wolf: "creature", fox: "creature", bear: "creature", rabbit: "creature", butterfly: "creature",
  robot: "creature", dinosaur: "creature", horse: "creature",
  flower: "plant", tree: "plant", rose: "plant", leaf: "plant", mushroom: "plant", cactus: "plant",
  building: "structure", tower: "structure", castle: "structure", house: "structure",
  bridge: "structure", pyramid: "structure", city: "structure",
  sun: "celestial", moon: "celestial", star: "celestial", planet: "celestial",
  earth: "celestial", comet: "celestial", galaxy: "celestial",
  heart: "symbol", diamond: "symbol", crown: "symbol", ring: "symbol", skull: "symbol",
  sword: "tool", guitar: "tool", key: "tool", book: "tool", cup: "tool", coffee: "tool",
  pizza: "tool", cake: "tool", clock: "tool", camera: "tool", phone: "tool",
};

function guessCategory(noun: string, rng: Rng): Category {
  const n = noun.toLowerCase();
  if (CATEGORY_HINTS[n]) return CATEGORY_HINTS[n];
  // letter-derived guess for unknown words — deterministic per noun
  const cats: Category[] = ["vehicle", "creature", "plant", "structure", "celestial", "symbol", "tool", "generic"];
  return cats[Math.floor(rng() * cats.length)];
}

// ─── primitive factories ────────────────────────────────────────────────────
function box(rng: Rng, w: number, h: number, d: number): THREE.BufferGeometry {
  return new THREE.BoxGeometry(Math.max(0.05, w), Math.max(0.05, h), Math.max(0.05, d));
}
function sphere(rng: Rng, r: number, seg = 9): THREE.BufferGeometry {
  return new THREE.SphereGeometry(Math.max(0.05, r), seg, Math.max(4, seg - 3));
}
function cyl(rng: Rng, rt: number, rb: number, h: number, seg = 9): THREE.BufferGeometry {
  return new THREE.CylinderGeometry(Math.max(0.02, rt), Math.max(0.02, rb), Math.max(0.05, h), seg);
}
function cone(rng: Rng, r: number, h: number, seg = 8): THREE.BufferGeometry {
  return new THREE.ConeGeometry(Math.max(0.04, r), Math.max(0.05, h), seg);
}
function torus(rng: Rng, r: number, tube: number, seg = 10): THREE.BufferGeometry {
  return new THREE.TorusGeometry(Math.max(0.08, r), Math.max(0.02, tube), 5, seg);
}
function starShape(rng: Rng, points: number, outer: number, inner: number): THREE.BufferGeometry {
  const s = new THREE.Shape();
  const n = Math.max(3, Math.floor(points));
  for (let i = 0; i < n * 2; i++) {
    const r = i % 2 === 0 ? outer : inner;
    const a = (i / (n * 2)) * Math.PI * 2 - Math.PI / 2;
    const px = Math.cos(a) * r, py = Math.sin(a) * r;
    if (i === 0) s.moveTo(px, py); else s.lineTo(px, py);
  }
  s.closePath();
  const g = new THREE.ExtrudeGeometry(s, { depth: 0.22, bevelEnabled: false });
  g.center();
  return g;
}
function heartShape(): THREE.BufferGeometry {
  const s = new THREE.Shape();
  s.moveTo(5, 5);
  s.bezierCurveTo(5, 5, 4, 0, 0, 0);
  s.bezierCurveTo(-6, 0, -6, 7, -6, 7);
  s.bezierCurveTo(-6, 11, -3, 15.4, 5, 19);
  s.bezierCurveTo(12, 15.4, 16, 11, 16, 7);
  s.bezierCurveTo(16, 7, 16, 0, 10, 0);
  s.bezierCurveTo(7, 0, 5, 5, 5, 5);
  const g = new THREE.ExtrudeGeometry(s, { depth: 3, bevelEnabled: true, bevelSize: 1, bevelThickness: 1, bevelSegments: 2, steps: 1 });
  g.center();
  return g;
}
function crescentShape(): THREE.BufferGeometry {
  const s = new THREE.Shape();
  s.absarc(0, 0, 1.0, Math.PI * 0.5, Math.PI * 1.5, false);
  s.absarc(0.35, 0, 0.72, Math.PI * 1.5, Math.PI * 0.5, true);
  const g = new THREE.ExtrudeGeometry(s, { depth: 0.3, bevelEnabled: false });
  g.center();
  return g;
}

const P = (
  geo: THREE.BufferGeometry,
  pos: [number, number, number],
  order: number,
  rot: [number, number, number] = [0, 0, 0],
  scale: [number, number, number] = [1, 1, 1],
  opacity = 0.9,
  spin?: Part["spin"]
): Part => ({ geo, pos, rot, scale, opacity, order, spin });

// ─── category constructors — each one BUILDS with the rng, never returns a
//     frozen constant. Same noun + same seed = same object; new seed = variant.

function buildVehicle(rng: Rng, noun: string): Part[] {
  const parts: Part[] = [];
  let o = 0;
  const isAir = /plane|jet|rocket|ufo|helicopter/.test(noun);
  const isBoat = /ship|boat|submarine/.test(noun);
  const len = rr(rng, 1.9, 2.6);

  if (isAir) {
    parts.push(P(cyl(rng, 0.16, 0.22, len, 10), [0, 0, 0], o++, [0, 0, Math.PI / 2]));
    parts.push(P(cone(rng, 0.17, 0.5, 10), [len / 2 + 0.24, 0, 0], o++, [0, 0, -Math.PI / 2]));
    const span = rr(rng, 2.2, 3.0);
    parts.push(P(box(rng, 0.6, 0.05, span), [0.1, 0, 0], o++));
    parts.push(P(box(rng, 0.35, 0.04, span * 0.4), [-len / 2 + 0.2, 0.08, 0], o++));
    parts.push(P(box(rng, 0.4, rr(rng, 0.4, 0.6), 0.05), [-len / 2 + 0.2, 0.3, 0], o++));
    if (/rocket/.test(noun)) {
      for (let i = 0; i < 3; i++) {
        const a = (i / 3) * Math.PI * 2;
        parts.push(P(box(rng, 0.07, 0.55, 0.4), [Math.cos(a) * 0.3 - len / 2 + 0.3, -0.1, Math.sin(a) * 0.3], o++, [0, -a, 0]));
      }
      parts.push(P(cone(rng, 0.18, 0.55, 8), [-len / 2 - 0.3, 0, 0], o++, [0, 0, Math.PI / 2], [1, 1, 1], 0.6));
    } else {
      parts.push(P(box(rng, 0.05, rr(rng, 0.8, 1.2), 0.09), [len / 2 + 0.5, 0, 0], o++, [0, 0, 0], [1, 1, 1], 0.9, { axis: "x", speed: rr(rng, 4, 7) }));
    }
  } else if (isBoat) {
    parts.push(P(cyl(rng, 0.5, 0.32, len, 4), [0, -0.3, 0], o++, [0, Math.PI / 4, Math.PI / 2], [1, 1, 0.55]));
    parts.push(P(cyl(rng, 0.035, 0.035, 1.4, 5), [0, 0.4, 0], o++));
    parts.push(P(box(rng, 0.02, 0.9, 0.7), [0.3, 0.6, 0], o++, [0, 0, 0], [1, 1, 1], 0.75));
    if (/submarine/.test(noun)) parts.push(P(sphere(rng, 0.2), [0, 0.15, 0], o++));
  } else {
    // ground vehicle — body, cabin, 4 wheels, lights
    const w = rr(rng, 0.9, 1.15);
    parts.push(P(box(rng, len, rr(rng, 0.4, 0.55), w), [0, 0.1, 0], o++));
    const cabW = len * rr(rng, 0.4, 0.55);
    parts.push(P(box(rng, cabW, rr(rng, 0.38, 0.5), w * 0.88), [rr(rng, -0.25, 0.05), 0.55, 0], o++));
    const wr = rr(rng, 0.24, 0.32);
    for (const [x, z] of [[len * 0.33, w * 0.55], [len * 0.33, -w * 0.55], [-len * 0.33, w * 0.55], [-len * 0.33, -w * 0.55]]) {
      parts.push(P(cyl(rng, wr, wr, 0.16, 10), [x, -0.28, z], o++, [Math.PI / 2, 0, 0], [1, 1, 1], 0.9, { axis: "z", speed: 0 }));
    }
    for (const z of [w * 0.3, -w * 0.3]) {
      parts.push(P(sphere(rng, 0.08, 6), [len / 2 + 0.03, 0.16, z], o++, [0, 0, 0], [1, 1, 1], 0.8));
    }
    if (/truck|bus/.test(noun)) parts.push(P(box(rng, len * 0.55, 0.7, w), [-len * 0.18, 0.62, 0], o++));
  }
  return parts;
}

function buildCreature(rng: Rng, noun: string): Part[] {
  const parts: Part[] = [];
  let o = 0;
  const isBird = /bird|butterfly|dragon/.test(noun);
  const isFish = /fish|submarine/.test(noun);
  const bodyR = rr(rng, 0.5, 0.68);

  if (isFish) {
    parts.push(P(sphere(rng, bodyR, 10), [0, 0, 0], o++, [0, 0, 0], [1.6, 0.85, 0.6]));
    parts.push(P(cone(rng, 0.34, 0.6, 4), [-1.05, 0, 0], o++, [0, 0, Math.PI / 2], [1, 1, 0.2]));
    parts.push(P(cone(rng, 0.2, 0.45, 3), [0, 0.48, 0], o++, [0, 0, -0.5], [1, 1, 0.15], 0.7));
    parts.push(P(sphere(rng, 0.07, 6), [0.55, 0.12, 0.28], o++));
    return parts;
  }

  // quadruped / bird body plan
  const bodyLen = rr(rng, 1.1, 1.5);
  parts.push(P(sphere(rng, bodyR, 10), [0, -0.15, 0], o++, [0, 0, 0], [1, 0.88, bodyLen / 1.2]));
  const headR = bodyR * rr(rng, 0.68, 0.8);
  const headZ = bodyLen * 0.55 + headR * 0.6;
  parts.push(P(sphere(rng, headR, 10), [0, 0.42, headZ], o++));
  // snout for mammals
  if (!isBird) parts.push(P(box(rng, 0.26, 0.2, 0.3), [0, 0.32, headZ + headR * 0.85], o++));
  // ears / horns / antennae — seeded
  const earKind = rng();
  for (const side of [-1, 1]) {
    if (earKind < 0.4) {
      parts.push(P(cone(rng, 0.14, rr(rng, 0.3, 0.45), 4), [side * 0.22, 0.42 + headR + 0.12, headZ], o++, [0, 0, side * -0.25]));
    } else if (earKind < 0.7) {
      parts.push(P(cone(rng, 0.13, 0.42, 4), [side * 0.34, 0.5 + headR, headZ - 0.05], o++, [0, 0, side * 2.6])); // floppy
    } else {
      parts.push(P(cyl(rng, 0.02, 0.02, 0.4, 4), [side * 0.15, 0.42 + headR + 0.18, headZ + 0.1], o++, [0.4, 0, side * 0.3]));
      parts.push(P(sphere(rng, 0.05, 5), [side * 0.2, 0.42 + headR + 0.4, headZ + 0.18], o++));
    }
  }
  // eyes
  for (const side of [-1, 1]) {
    parts.push(P(sphere(rng, 0.06, 6), [side * headR * 0.55, 0.5, headZ + headR * 0.72], o++, [0, 0, 0], [1, 1, 1], 0.95));
  }
  // legs or wings
  if (isBird) {
    for (const side of [-1, 1]) {
      parts.push(P(cone(rng, 0.45, rr(rng, 0.8, 1.1), 3), [side * 0.15, 0.3, 0.1], o++, [0, 0, side * -0.7], [1, 1, 0.15], 0.7, { axis: "z", speed: side * 1.5 }));
    }
    parts.push(P(cone(rng, 0.2, 0.55, 3), [-0.62, 0.05, 0], o++, [0, 0, Math.PI / 2 + 0.4], [1, 1, 0.15], 0.7));
    parts.push(P(cone(rng, 0.08, 0.24, 5), [0, 0.4, headZ + headR + 0.08], o++, [0, 0, -Math.PI / 2]));
  } else {
    const legR = bodyR * 0.2;
    for (const [x, z] of [[0.42, 0.42], [0.42, -0.42], [-0.42, 0.42], [-0.42, -0.42]]) {
      parts.push(P(cyl(rng, legR, legR * 0.9, rr(rng, 0.55, 0.75), 6), [x * bodyR, -0.62, z * bodyLen * 0.6], o++));
    }
    // tail — arc of segments, seeded curl
    const curl = rr(rng, 1.6, 2.8);
    const prev = new THREE.Vector3(0, -0.2, -bodyLen * 0.62);
    for (let i = 1; i <= 4; i++) {
      const t = i / 4;
      const p = new THREE.Vector3(Math.sin(t * curl) * 0.3, -0.25 + t * rr(rng, 0.7, 1.0), -bodyLen * 0.62 - t * 0.45);
      const mid = prev.clone().lerp(p, 0.5);
      parts.push(P(sphere(rng, 0.09 - t * 0.03, 5), [mid.x, mid.y, mid.z], o++));
      prev.copy(p);
    }
  }
  return parts;
}

function buildPlant(rng: Rng, noun: string): Part[] {
  const parts: Part[] = [];
  let o = 0;
  const isTree = /tree|cactus/.test(noun);
  if (isTree) {
    const h = rr(rng, 0.8, 1.1);
    parts.push(P(cyl(rng, 0.12, 0.2, h, 7), [0, -0.7, 0], o++));
    const tiers = 2 + Math.floor(rng() * 2);
    for (let i = 0; i < tiers; i++) {
      const r = (0.95 - i * 0.24) * rr(rng, 0.85, 1.1);
      parts.push(P(cone(rng, r, rr(rng, 0.7, 0.95), 8), [0, -0.15 + i * 0.58, 0], o++));
    }
  } else {
    // flower: stem + petals around a core, seeded petal count
    parts.push(P(cyl(rng, 0.045, 0.07, 1.4, 6), [0, -0.4, 0], o++));
    parts.push(P(sphere(rng, 0.2, 8), [0, 0.42, 0], o++));
    const petals = 5 + Math.floor(rng() * 4);
    for (let i = 0; i < petals; i++) {
      const a = (i / petals) * Math.PI * 2;
      parts.push(P(sphere(rng, 0.26, 7), [Math.cos(a) * 0.42, 0.42, Math.sin(a) * 0.42], o++, [0, -a, 0], [1, 0.32, 0.55], 0.75));
    }
    parts.push(P(sphere(rng, 0.18, 6), [0.3, -0.45, 0], o++, [0, 0, -0.5], [1.6, 0.3, 0.7], 0.7));
  }
  return parts;
}

function buildStructure(rng: Rng, noun: string): Part[] {
  const parts: Part[] = [];
  let o = 0;
  if (/pyramid/.test(noun)) {
    parts.push(P(cone(rng, 1.2, 1.6, 4), [0, 0, 0], o++, [0, Math.PI / 4, 0]));
    return parts;
  }
  const tiers = 2 + Math.floor(rng() * 3);
  let y = -0.9;
  let w = rr(rng, 1.2, 1.5);
  for (let i = 0; i < tiers; i++) {
    const h = rr(rng, 0.7, 1.1);
    parts.push(P(box(rng, w, h, w * rr(rng, 0.8, 1)), [0, y + h / 2, 0], o++));
    y += h;
    w *= rr(rng, 0.62, 0.8);
  }
  parts.push(P(cone(rng, w * 0.35, rr(rng, 0.4, 0.7), 6), [0, y + 0.25, 0], o++));
  // window grid lines on the base tier (thin boxes)
  for (let i = -1; i <= 1; i++) {
    parts.push(P(box(rng, 0.02, 0.8, 0.02), [i * 0.4, -0.5, 0.68], o++, [0, 0, 0], [1, 1, 1], 0.5));
  }
  return parts;
}

function buildCelestial(rng: Rng, noun: string): Part[] {
  const parts: Part[] = [];
  let o = 0;
  if (/moon/.test(noun)) {
    parts.push(P(crescentShape(), [0, 0, 0], o++));
    return parts;
  }
  if (/star/.test(noun)) {
    parts.push(P(starShape(rng, 5, 1.1, 0.45), [0, 0, 0], o++));
    return parts;
  }
  // sun / planet / comet / galaxy: core + seeded rays or rings
  const r = rr(rng, 0.5, 0.7);
  parts.push(P(sphere(rng, r, 11), [0, 0, 0], o++));
  if (/sun|comet/.test(noun)) {
    const rays = 10 + Math.floor(rng() * 5);
    for (let i = 0; i < rays; i++) {
      const a = (i / rays) * Math.PI * 2;
      const ray = new THREE.CylinderGeometry(0.015, 0.015, rr(rng, 0.3, 0.5), 4);
      parts.push(P(ray, [Math.cos(a) * (r + 0.28), Math.sin(a) * (r + 0.28), 0], o++, [0, 0, a + Math.PI / 2], [1, 1, 1], 0.7));
    }
  }
  if (/planet|galaxy|earth/.test(noun)) {
    parts.push(P(torus(rng, r + rr(rng, 0.3, 0.5), 0.03, 14), [0, 0, 0], o++, [Math.PI / 2.4, 0, 0], [1, 1, 1], 0.6, { axis: "z", speed: 0.4 }));
  }
  return parts;
}

function buildSymbol(rng: Rng, noun: string): Part[] {
  const parts: Part[] = [];
  let o = 0;
  if (/heart/.test(noun)) {
    const h = P(heartShape(), [0, 0, 0], o++);
    h.scale = [0.075, 0.075, 0.075];
    h.rot = [0, 0, Math.PI];
    parts.push(h);
    return parts;
  }
  if (/diamond/.test(noun)) {
    parts.push(P(new THREE.OctahedronGeometry(0.9), [0, 0, 0], o++, [0, 0, 0], [1, 1.35, 1]));
    parts.push(P(torus(rng, 0.62, 0.02, 12), [0, 0.28, 0], o++, [Math.PI / 2, 0, 0], [1, 1, 1], 0.5));
    return parts;
  }
  if (/crown/.test(noun)) {
    parts.push(P(cyl(rng, 0.7, 0.75, 0.4, 12), [0, -0.3, 0], o++, [0, 0, 0], [1, 1, 1], 0.85));
    const spikes = 5 + Math.floor(rng() * 3);
    for (let i = 0; i < spikes; i++) {
      const a = (i / spikes) * Math.PI * 2;
      parts.push(P(cone(rng, 0.13, rr(rng, 0.45, 0.6), 4), [Math.cos(a) * 0.7, 0.12, Math.sin(a) * 0.7], o++));
      parts.push(P(sphere(rng, 0.06, 6), [Math.cos(a) * 0.7, 0.46, Math.sin(a) * 0.7], o++));
    }
    return parts;
  }
  if (/ring/.test(noun)) {
    parts.push(P(torus(rng, 0.7, 0.12, 14), [0, 0, 0], o++, [Math.PI / 2.6, 0, 0]));
    parts.push(P(new THREE.OctahedronGeometry(0.22), [0, 0.62, 0.28], o++));
    return parts;
  }
  // generic symbol: star + orbit ring
  parts.push(P(starShape(rng, 4 + Math.floor(rng() * 4), 1.0, rr(rng, 0.35, 0.5)), [0, 0, 0], o++));
  parts.push(P(torus(rng, 1.25, 0.02, 14), [0, 0, 0], o++, [Math.PI / 2.2, 0, 0], [1, 1, 1], 0.45, { axis: "z", speed: 0.6 }));
  return parts;
}

function buildTool(rng: Rng, noun: string): Part[] {
  const parts: Part[] = [];
  let o = 0;
  if (/sword/.test(noun)) {
    parts.push(P(box(rng, 0.15, 1.7, 0.03), [0, 0.75, 0], o++));
    parts.push(P(cone(rng, 0.1, 0.3, 4), [0, 1.75, 0], o++));
    parts.push(P(box(rng, 0.6, 0.09, 0.12), [0, -0.15, 0], o++));
    parts.push(P(cyl(rng, 0.06, 0.06, 0.45, 6), [0, -0.42, 0], o++));
    parts.push(P(sphere(rng, 0.09, 6), [0, -0.7, 0], o++));
    return parts;
  }
  if (/coffee|cup/.test(noun)) {
    parts.push(P(new THREE.CylinderGeometry(0.5, 0.38, 0.8, 12, 1, true), [0, -0.2, 0], o++));
    parts.push(P(cyl(rng, 0.38, 0.38, 0.05, 12), [0, -0.6, 0], o++));
    parts.push(P(torus(rng, 0.22, 0.05, 10), [0.56, -0.2, 0], o++, [0, 0, -Math.PI / 2]));
    return parts;
  }
  if (/book/.test(noun)) {
    parts.push(P(box(rng, 1.3, 0.22, 1.7), [0, 0, 0], o++));
    parts.push(P(box(rng, 0.1, 0.26, 1.7), [-0.65, 0, 0], o++));
    return parts;
  }
  if (/clock/.test(noun)) {
    parts.push(P(torus(rng, 0.8, 0.09, 16), [0, 0, 0], o++));
    parts.push(P(box(rng, 0.05, 0.55, 0.03), [0, 0.22, 0], o++, [0, 0, 0.6], [1, 1, 1], 0.9, { axis: "z", speed: -0.5 }));
    parts.push(P(box(rng, 0.04, 0.38, 0.03), [0, 0.14, 0], o++, [0, 0, -1.2], [1, 1, 1], 0.9, { axis: "z", speed: -0.08 }));
    return parts;
  }
  if (/guitar/.test(noun)) {
    parts.push(P(sphere(rng, 0.5, 10), [0, -0.4, 0], o++, [0, 0, 0], [1, 1.25, 0.4]));
    parts.push(P(sphere(rng, 0.38, 9), [0, 0.25, 0], o++, [0, 0, 0], [1, 1.1, 0.4]));
    parts.push(P(cyl(rng, 0.07, 0.07, 1.3, 6), [0, 1.1, 0], o++));
    parts.push(P(box(rng, 0.24, 0.3, 0.08), [0, 1.85, 0], o++));
    return parts;
  }
  // generic tool: handle + head + detail
  parts.push(P(cyl(rng, 0.08, 0.1, rr(rng, 1.0, 1.5), 7), [0, -0.3, 0], o++));
  parts.push(P(box(rng, rr(rng, 0.5, 0.8), rr(rng, 0.3, 0.5), rr(rng, 0.2, 0.4)), [0, 0.65, 0], o++));
  parts.push(P(sphere(rng, 0.12, 7), [0, 1.0, 0], o++));
  return parts;
}

function buildGeneric(rng: Rng, noun: string): Part[] {
  // pure generative construction — coherent symmetric assembly from the seed.
  // P48: the noun's LETTERS shape its structure so "dragon" ≠ "satellite" ≠
  // "laptop" — letters add body segments, and letter SHAPES add a distinct
  // silhouette (tall letters → vertical stack, wide letters → horizontal).

  // letter-derived profile
  let tall = 0, wide = 0, dense = 0, voiced = 0;
  for (const ch of noun) {
    if ("lthbfkd".includes(ch)) tall++;
    if ("mw".includes(ch)) wide++;
    if ("bdo".includes(ch)) dense++;
    if ("aeiou".includes(ch)) voiced++;
  }
  const vRatio = voiced / Math.max(1, noun.length);

  const parts: Part[] = [];
  let o = 0;

  const coreKind = rng();
  if (coreKind < 0.34) parts.push(P(sphere(rng, rr(rng, 0.4, 0.7), 10), [0, 0, 0], o++));
  else if (coreKind < 0.67) parts.push(P(box(rng, rr(rng, 0.6, 1.0), rr(rng, 0.6, 1.0), rr(rng, 0.6, 1.0)), [0, 0, 0], o++));
  else parts.push(P(new THREE.OctahedronGeometry(rr(rng, 0.5, 0.8)), [0, 0, 0], o++));

  const ringR = rr(rng, 0.9, 1.4);
  const isTallPro = dense > 1 || tall > 1 || tall > wide;
  const isWidePro = (!isTallPro && (wide > 0 || dense > 1));

  if (dense >= 1) { // squat/heavy
    parts.push(P(box(rng, ringR * 0.9, ringR * 0.55, ringR * 0.9), [0, 0.05, 0], o++));
    parts.push(P(box(rng, ringR * 0.55, ringR * 0.3, ringR * 0.55), [0, 0.45, 0], o++));
    parts.push(P(cyl(rng, 0.06, 0.06, ringR * 0.5, 5), [0, -0.2, 0], o++, [0, 0, Math.PI / 2]));
    parts.push(P(cyl(rng, 0.3, 0.3, 0.16, 9), [ringR * 0.25, -0.15, 0], o++, [0, 0, Math.PI/2], [1,1,1], 0.85, { axis: "z", speed: 1.2 }));
  } else if (isTallPro) {
    // vertical stack — towers, obelisks, crystals, antennae
    const tiers = 2 + Math.floor(rng() * 3);
    for (let i = 0; i < tiers; i++) {
      const tierW = ringR * 0.5 * (1 - i * 0.28);
      const tierH = rr(rng, 0.5, 0.8);
      parts.push(P(box(rng, tierW, tierH, tierW * 0.8), [0, -0.55 + i * tierH + i * 0.05, 0], o++));
    }
    parts.push(P(cyl(rng, 0.03, 0.03, rr(rng, 0.5, 0.9), 4), [0, 0.9, 0], o++));
    parts.push(P(sphere(rng, 0.08, 6), [0, 1.25, 0], o++));
  } else if (isWidePro) {
    // horizontal spread — blades/wings/dish
    const dish = ringR * 0.6;
    parts.push(P(cyl(rng, dish, dish, 0.08, 12), [0, 0.45, 0], o++, [Math.PI / 2, 0, 0]));
    parts.push(P(cyl(rng, 0.03, 0.03, ringR * 0.5, 5), [0, -0.15, 0], o++, [0, 0, Math.PI / 2]));
    parts.push(P(box(rng, 0.06, ringR * 0.34, 0.02), [0, 0.4, 0], o++, [0, 0, 0], [1,1,1], 0.6, { axis: "z", speed: 1.4 }));
    for (const side of [-1, 1]) {
      parts.push(P(box(rng, 0.1, ringR * 0.3, 0.02), [side * 0.5, 0.2, 0], o++, [0, 0, side * -0.5], [1,1,1], 0.75, { axis: "z", speed: side * 1.4 }));
    }
  } else {
    // balanced: core + satellites + rings below
    const n = 3 + Math.floor(rng() * 4);
    for (let i = 0; i < n; i++) {
      const a = (i / n) * Math.PI * 2;
      const kind = rng();
      const geo = kind < 0.5 ? sphere(rng, rr(rng, 0.1, 0.2), 7) : kind < 0.8 ? box(rng, 0.2, 0.2, 0.2) : cone(rng, 0.14, 0.3, 6);
      parts.push(P(geo, [Math.cos(a) * ringR, rr(rng, -0.3, 0.3), Math.sin(a) * ringR], o++, [0, -a, 0], [1, 1, 1], 0.8));
    }
  }

  // a unifying halo (tilted by letter profile)
  const rings = 1 + Math.floor(rng() * 2);
  for (let i = 0; i < rings; i++) {
    parts.push(P(torus(rng, ringR + 0.15 + i * 0.25, 0.02, 14), [0, 0, 0], o++, [Math.PI / 2 + rr(rng, -0.4, 0.4), 0, 0], [1, 1, 1], 0.45, { axis: "z", speed: rr(rng, 0.2, 0.7) * (rng() < 0.5 ? -1 : 1) }));
  }
  if (vRatio < 0.2) {
    parts.push(P(cyl(rng, 0.02, 0.02, rr(rng, 0.5, 0.9), 4), [0, rr(rng, 0.7, 1.0), 0], o++));
    parts.push(P(sphere(rng, 0.07, 6), [0, 1.35, 0], o++));
  }
  if (vRatio > 0.6) {
    parts.push(P(sphere(rng, 0.16, 6), [0, 0.15, 0.55], o++, [0, 0, 0], [1, 0.5, 1], 0.7));
  }
  return parts;
}

// ─── the constructor ────────────────────────────────────────────────────────
export interface Constructed {
  parts: Part[];
  category: Category;
  seed: number;
}

/**
 * Build an object for ANY noun, in real time. Deterministic per (noun, seed).
 * Pass a fresh seed to get a new variant of the same noun.
 */
export function construct(noun: string, seed?: number): Constructed {
  const clean = noun.trim().toLowerCase().replace(/[^a-z0-9 ]/g, "");
  const s = seed ?? hashSeed(clean || "object");
  const rng = mulberry32(s);
  const category = guessCategory(clean, rng);
  let parts: Part[];
  switch (category) {
    case "vehicle": parts = buildVehicle(rng, clean); break;
    case "creature": parts = buildCreature(rng, clean); break;
    case "plant": parts = buildPlant(rng, clean); break;
    case "structure": parts = buildStructure(rng, clean); break;
    case "celestial": parts = buildCelestial(rng, clean); break;
    case "symbol": parts = buildSymbol(rng, clean); break;
    case "tool": parts = buildTool(rng, clean); break;
    default: parts = buildGeneric(rng, clean); break;
  }
  // normalize: center the assembly vertically around origin
  if (parts.length) {
    let minY = Infinity, maxY = -Infinity;
    for (const p of parts) { minY = Math.min(minY, p.pos[1]); maxY = Math.max(maxY, p.pos[1]); }
    const mid = (minY + maxY) / 2;
    for (const p of parts) p.pos[1] -= mid;
  }
  return { parts, category, seed: s };
}

/** Known-noun quick list for the picker UI (still constructed live). */
export const KNOWN_NOUNS = Object.keys(CATEGORY_HINTS);
