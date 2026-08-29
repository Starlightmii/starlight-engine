/**
 * P1 — LIVING INTELLIGENCE FIELD.
 *
 * The persona is not a face, a character, a hologram, a sphere, or a renderer.
 * The persona is a LIVING INTELLIGENCE FIELD — a persistent field of luminous
 * intelligence that continuously reorganizes through several... [truncated]
 */
import type { PersonaId, Phase, EmotionEvent } from "./store/holo";

// ─── Public types ───────────────────────────────────────────────────────────

export interface FieldState {
  persona: PersonaId;
  phase: Phase;
  /** 0..1 mouth openness (live viseme). */
  mouth: number;
  emotion: EmotionEvent;
  /** 0..1 instantaneous audio burst (speaking transient). Decays fast. */
  energyBurst?: number;
  now: number; // seconds
  dt: number;  // seconds since last frame
}

interface Node {
  // position relative to field core, in field-local units (radius ≈ 1)
  x: number; y: number; z: number;
  // live (dynamic) position — where the node actually is right now
  cx: number; cy: number; cz: number;
  // velocity
  vx: number; vy: number; vz: number;
  // angular drift on the sphere (attention orbits the field)
  az: number;   // azimuth
  pol: number;  // polar
  // 0 = exists in the visible hemisphere shell, 1 = submerged in the dark
  depth: number;
  // excitation 0..1 — fed by phase, emotion, speech, instability, heartbeat
  excite: number;
  // stable per-node pseudo-random seed
  seed: number;
  // node "temperature" drives brightness/size
  temp: number;
}

export interface FieldPulse {
  // global coherence 0..1 — how "in formation" the field is (for FX/UI)
  coherence: number;
  // live beat 0..1 — the field breathes even at rest
  beat: number;
  // instability 0..1 — emotional turbulence bursting particles off the surface
  instability: number;
}

// P2 — LIFE UNIFORMS. State changes ONLY mutate these scalars (never nodes,
// never allocations). render() reads them every frame and folds them into
// the existing motion/brightness math.
export interface LifeUniforms {
  breathRate: number;    // multiplier on the heartbeat rate
  flowIn: number;        // 0..1 inward pull (LISTENING absorbs)
  flowOut: number;       // 0..1 outward push (SPEAKING radiates)
  turbulence: number;    // additive instability (THINKING churns, ERROR strains)
  dissolve: number;      // 0..1 graph-ness (THINKING constellation dissolve)
  contract: number;      // 0..1 sharp contraction (INTERRUPTED flinch)
  colorTemp: number;      // 0 cool … 1 warm (persona crossfade target)
  dim: number;           // 0..1 overall dimming (OFFLINE sleeps, BOOTING warms)
  label: string;         // current life state name (introspection/tests)
}

// Task-shaped clusters that live INSIDE the field (THINKING constellation).
interface Cluster {
  // anchor point inside the field
  x: number; y: number; z: number;
  // current life 0..1 (forms, holds, dissolves)
  life: number;
  // motion of the anchor
  ph: number;
  // which nodes belong (indices)
  members: number[];
  // this cluster's signature hue offset (subtle, unified)
  tone: number;
}

// ─── Field engine ────────────────────────────────────────────────────────────

export class FieldEngine {
  readonly count: number;
  private nodes: Node[] = [];
  private clusters: Cluster[] = [];
  private W = 0;
  private H = 0;
  // slow global clock; coherent phase-space rotation
  private rotY = 0;
  private rotX = 0;
  // smoothed drivers
  private sMouth = 0;
  private sEnergy = 0;
  private sCuriosity = 0;
  private sSerious = 0;
  private sWarmth = 0;
  private sHumor = 0;
  private sConfidence = 0;
  private instability = 0;
  private coherence = 1;
  private beat = 0;
  private beatPh = 0;
  private lastPhase: Phase = "IDLE";
  private thinkingT = 0;
  // persona color endpoints (field stays monochrome-ish; persona tints it)
  private tint: [number, number, number] = [110, 231, 160];
  private tintTarget: [number, number, number] = [110, 231, 160];
  // speech convolution: a short window of recent mouth values
  private speechWin: number[] = new Array(24).fill(0);
  private speechIdx = 0;

  // P2 — LIFE UNIFORMS: the only mutable channel for state changes. One
  // pre-allocated object, mutated in place. No per-frame allocation.
  readonly uniforms: LifeUniforms = {
    breathRate: 1, flowIn: 0, flowOut: 0, turbulence: 0, dissolve: 0,
    contract: 0, colorTemp: 0.5, dim: 0, label: "BOOTING",
  };
  private uSmooth: LifeUniforms = { ...this.uniforms }; // eased copy

  /**
   * P2 — apply a life-state to the uniforms (state machine → field, cheap).
   * Returns the uniforms for chaining/tests. Rate hints (tokens/s, partials/s)
   * scale the effect continuously instead of snapping.
   */
  applyLife(life: string, rate = 0, warmPersona = false): LifeUniforms {
    const u = this.uniforms;
    u.label = life;
    switch (life) {
      case "OFFLINE":    u.breathRate = 0.35; u.flowIn = 0; u.flowOut = 0; u.turbulence = 0; u.dissolve = 0; u.contract = 0; u.dim = 0.45; break;
      case "BOOTING":    u.breathRate = 1.6;  u.flowIn = 0.2; u.flowOut = 0; u.turbulence = 0.05; u.dissolve = 0.15; u.contract = 0; u.dim = 0.15; break;
      case "LISTENING":  u.breathRate = 1.3;  u.flowIn = 0.85; u.flowOut = 0; u.turbulence = 0.04; u.dissolve = 0.08; u.contract = 0; u.dim = 0; break;
      case "THINKING":   u.breathRate = 0.8;  u.flowIn = 0.1; u.flowOut = 0; u.turbulence = 0.12 + Math.min(0.5, rate / 40); u.dissolve = 0.8; u.contract = 0; u.dim = 0; break;
      case "SPEAKING":   u.breathRate = 1.5;  u.flowIn = 0; u.flowOut = 0.9; u.turbulence = 0.08; u.dissolve = 0.05; u.contract = 0; u.dim = 0; break;
      case "INTERRUPTED": u.breathRate = 2.6; u.flowIn = 0.6; u.flowOut = 0; u.turbulence = 0.25; u.dissolve = 0; u.contract = 1; u.dim = 0.1; break;
      case "ERROR":      u.breathRate = 0.5;  u.flowIn = 0; u.flowOut = 0; u.turbulence = 0.35; u.dissolve = 0.3; u.contract = 0.35; u.dim = 0.5; break;
      default:           u.breathRate = 1;    u.flowIn = 0; u.flowOut = 0; u.turbulence = 0; u.dissolve = 0; u.contract = 0; u.dim = 0; break; // IDLE
    }
    // LISTENING partial rate → stronger inward current; THINKING token rate
    // already feeds turbulence above; SPEAKING rides the mouth envelope.
    if (life === "LISTENING") u.flowIn = 0.55 + Math.min(0.4, rate / 30);
    u.colorTemp = warmPersona ? 0.85 : 0.15;
    return u;
  }

  constructor(count = 1400) {
    this.count = count;
    this.nodes = new Array(count);
    // distribute on a sphere shell (fibonacci for even coverage), with slight
    // radial jitter so it's a volumetric shell, not a thin skin.
    const golden = Math.PI * (3 - Math.sqrt(5));
    for (let i = 0; i < count; i++) {
      const y = 1 - (i / (count - 1)) * 2;          // -1..1
      const rad = Math.sqrt(Math.max(0, 1 - y * y));
      const th = golden * i;
      const jitter = 0.86 + 0.26 * hash(i * 0.731);
      this.nodes[i] = {
        x: Math.cos(th) * rad * jitter,
        y: y * jitter,
        z: Math.sin(th) * rad * jitter,
        cx: Math.cos(th) * rad * jitter,
        cy: y * jitter,
        cz: Math.sin(th) * rad * jitter,
        vx: 0, vy: 0, vz: 0,
        az: th, pol: Math.acos(clamp(y, -1, 1)),
        depth: 0,
        excite: 0,
        seed: hash(i * 12.9898),
        temp: 0.35 + 0.4 * hash(i * 3.7),
      };
    }
    // pre-create a pool of clusters (reused)
    for (let c = 0; c < 4; c++) {
      this.clusters.push({
        x: 0, y: 0, z: 0, life: 0, ph: hash(c * 7.7) * Math.PI * 2,
        members: [], tone: hash(c * 3.3),
      });
    }
  }

  /** Set the canvas pixel size. */
  resize(w: number, h: number) {
    this.W = w;
    this.H = h;
  }

  get pulse(): FieldPulse {
    return { coherence: this.coherence, beat: this.beat, instability: this.instability };
  }

  /**
   * Advance + draw one frame. `ctx` is the destination 2D context. The field
   * paints itself additively onto pure black so it composits over any backdrop.
   */
  render(ctx: CanvasRenderingContext2D, s: FieldState) {
    const { W, H } = this;
    if (W < 4 || H < 4) return;
    const dt = Math.min(0.05, Math.max(0.001, s.dt));
    const t = s.now;

    // ── smooth the drivers (no snapping; everything flows) ──
    const l = (a: number, b: number, k: number) => a + (b - a) * Math.min(1, k * dt * 60);
    this.sMouth = l(this.sMouth, s.mouth, 0.5);
    this.sEnergy = l(this.sEnergy, s.emotion.energy, 0.12);
    this.sCuriosity = l(this.sCuriosity, s.emotion.curiosity, 0.1);
    this.sSerious = l(this.sSerious, s.emotion.seriousness, 0.1);
    this.sWarmth = l(this.sWarmth, s.emotion.warmth, 0.1);
    this.sHumor = l(this.sHumor, s.emotion.humor, 0.1);
    this.sConfidence = l(this.sConfidence, s.emotion.confidence, 0.1);

    // persona tint cross-fade (a mood, never a costume). P2 spec colors:
    // moonlight #C4B5FD (soft violet), zero_two #F472B6 (warm pink).
    const target: [number, number, number] =
      s.persona === "zero_two" ? [244, 114, 182] : [196, 181, 253];
    this.tintTarget = target;
    for (let i = 0; i < 3; i++) this.tint[i] = l(this.tint[i], target[i], 0.06);

    // ── speech convolution window → who recently spoke shapes motion ──
    this.speechWin[this.speechIdx] = this.sMouth;
    this.speechIdx = (this.speechIdx + 1) % this.speechWin.length;
    let speechEnergy = 0;
    for (let i = 0; i < this.speechWin.length; i++) speechEnergy += this.speechWin[i];
    speechEnergy /= this.speechWin.length;
    const burst = clamp((s.energyBurst ?? 0) + this.sMouth, 0, 1);

    // ── P2: ease the smoothed uniforms toward targets (state flows, never snaps) ──
    const su = this.uSmooth, tu = this.uniforms;
    const kU = Math.min(1, dt * 5);
    su.breathRate += (tu.breathRate - su.breathRate) * kU;
    su.flowIn += (tu.flowIn - su.flowIn) * kU;
    su.flowOut += (tu.flowOut - su.flowOut) * kU;
    su.turbulence += (tu.turbulence - su.turbulence) * kU;
    su.dissolve += (tu.dissolve - su.dissolve) * kU;
    su.contract += (tu.contract - su.contract) * kU;
    su.dim += (tu.dim - su.dim) * kU;

    // ── instability: emotional turbulence + life turbulence + speech burst.
    //    TRUTHFUL: derived from real state + emotion, not a knob. ──
    const turbulence =
      s.emotion.energy * 0.4 +
      Math.abs(s.emotion.seriousness - 0.5) * 0.7 +
      s.emotion.humor * 0.25 +
      burst * 0.3 +
      su.turbulence;
    this.instability = l(this.instability, clamp(turbulence, 0, 1), 0.08);

    // ── heartbeat: breathRate uniform scales the resting pulse ──
    const beatRate = (0.6 + this.sEnergy * 1.2 + burst * 2.0) * su.breathRate;
    this.beatPh += dt * beatRate * Math.PI * 2;
    this.beat = 0.5 + 0.5 * Math.sin(this.beatPh);

    // ── phase + state-space ──
    const speaking = s.phase === "SPEAKING";
    const thinking = s.phase === "THINKING";
    const listening = s.phase === "LISTENING";
    if (s.phase !== this.lastPhase) {
      if (s.phase === "THINKING") this.thinkingT = 0;
      this.lastPhase = s.phase;
    }
    if (thinking) this.thinkingT += dt;

    // coherence target by phase: high in IDLE, dips during THINKING (field
    // partially dissolves into a graph), surges with speech, tightens when
    // listening. P2: the dissolve uniform deepens the graph-ness directly.
    let coherTarget = 0.9;
    if (thinking) coherTarget = 0.45;
    else if (speaking) coherTarget = 0.7;
    else if (listening) coherTarget = 1.0;
    coherTarget -= su.dissolve * 0.25;
    this.coherence = l(this.coherence, clamp(coherTarget, 0.1, 1), 0.07);

    // attention rotation: slow constant drift + curiosity spin + speech push
    this.rotY += dt * (0.16 + this.sCuriosity * 0.5 + burst * 0.9);
    this.rotX = Math.sin(t * 0.13) * (0.12 + this.sSerious * 0.3);

    // ── manage clusters (internal constellation structures) ──
    this.stepClusters(s, dt, thinking, t);

    // ── render setup ──
    ctx.clearRect(0, 0, W, H);
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, W, H);
    const cx = W / 2;
    const cy = H / 2;
    const R = Math.min(W, H) * 0.46;
    const cosY = Math.cos(this.rotY), sinY = Math.sin(this.rotY);
    const cosX = Math.cos(this.rotX), sinX = Math.sin(this.rotX);

    ctx.globalCompositeOperation = "lighter";

    // breathing radius — the field inhales into a core on wake, exhales on speech.
    // P2 uniforms: flowIn contracts the whole field (listening absorbs),
    // flowOut expands it (speaking radiates), contract is the INTERRUPTED
    // flinch — a sharp radial squeeze.
    const breathe = 1 + 0.03 * Math.sin(this.beatPh) * (0.4 + this.sEnergy);
    const speakSpread = 1 + this.sMouth * 0.22 + su.flowOut * 0.10;   // radiates while talking
    const listenTight = 1 - (listening ? 0.16 : 0) - su.flowIn * 0.12; // tightens when absorbing
    const contractR = 1 - su.contract * 0.22;                          // flinch squeeze
    const fieldR = R * breathe * speakSpread * listenTight * contractR;

    // ── update + draw nodes ──
    const n = this.nodes.length;
    const thinkMix = this.coherence < 0.7 ? (0.7 - this.coherence) / 0.45 : 0; // 0..1
    for (let i = 0; i < n; i++) {
      const p = this.nodes[i];

      // home position on the (breathing) sphere
      const hx = p.x * fieldR;
      const hy = p.y * fieldR;
      const hz = p.z * fieldR;

      // ── attention flow: slow orbital current around the field ──
      // curiosity speeds the orbit; confidence steadies it; energy agitates.
      const orbit = 0.3 + this.sCuriosity * 0.9 + this.sEnergy * 0.4;
      p.az += dt * orbit * (0.5 + p.seed) * (this.sConfidence > 0.5 ? 1 : 0.7);
      // spiral the polar angle slowly so attention drifts over the whole field
      p.pol += dt * 0.05 * Math.sin(p.seed * 20 + t * 0.1);

      // ── node target: spherical home, optionally pulled toward a cluster ──
      let tx = hx, ty = hy, tz = hz;
      const cl = this.nodeCluster(i);
      if (cl && cl.life > 0.01) {
        // member nodes form a tight local constellation around the cluster anchor
        const pull = cl.life * thinkMix * 0.85;
        const mx = cl.x * fieldR * 0.5;
        const my = cl.y * fieldR * 0.5;
        const mz = cl.z * fieldR * 0.5;
        // small per-node offset inside the cluster (local constellation shape)
        const ox = (hash(i * 1.1) - 0.5) * fieldR * 0.34;
        const oy = (hash(i * 1.7) - 0.5) * fieldR * 0.34;
        const oz = (hash(i * 2.3) - 0.5) * fieldR * 0.34;
        tx = hx * (1 - pull) + (mx + ox) * pull;
        ty = hy * (1 - pull) + (my + oy) * pull;
        tz = hz * (1 - pull) + (mz + oz) * pull;
      }

      // ── P2 radial life-flow: speaking pushes outward from the core,
      //    listening draws inward — a gentle current, not a snap. ──
      if (su.flowOut > 0.01 || su.flowIn > 0.01) {
        const nl = Math.hypot(hx, hy, hz) || 1;
        const dir = (su.flowOut - su.flowIn) * 26 * dt;
        p.vx += (hx / nl) * dir;
        p.vy += (hy / nl) * dir;
        p.vz += (hz / nl) * dir;
      }

      // spring toward target (this is what makes motion feel fluid, not linear)
      const k = 6.0;
      p.vx += (tx - p.cx) * k * dt;
      p.vy += (ty - p.cy) * k * dt;
      p.vz += (tz - p.cz) * k * dt;

      // ── instability bursts: particles blown off the surface and reabsorbed ──
      if (this.instability > 0.25 && hash(i * 5.13 + Math.floor(t * 3)) < this.instability * 0.05) {
        const imp = this.instability * 90 * (0.5 + p.seed);
        p.vx += (hash(i * 1.3 + t) - 0.5) * imp;
        p.vy += (hash(i * 1.9 + t) - 0.5) * imp;
        p.vz += (hash(i * 2.7 + t) - 0.5) * imp;
        p.excite = Math.min(1, p.excite + 0.8);
      }

      // speech convolves into radial breathing waves that move around the field
      if (speaking || speechEnergy > 0.04) {
        const wave = Math.sin(p.az * 3 + t * (4 + this.sEnergy * 6)) * speechEnergy;
        p.vx += Math.cos(p.az) * wave * 14 * dt * (1 + burst);
        p.vy += Math.sin(p.pol * 2) * wave * 10 * dt;
        p.excite = Math.min(1, p.excite + speechEnergy * 0.6);
      }

      // damping + integrate (velocity carries the fluid motion)
      const damp = Math.exp(-dt * 3.2);
      p.vx *= damp; p.vy *= damp; p.vz *= damp;
      p.cx += p.vx * dt;
      p.cy += p.vy * dt;
      p.cz += p.vz * dt;
      // hard-pull toward target so it never drifts off forever
      p.cx += (tx - p.cx) * Math.min(1, dt * 4);
      p.cy += (ty - p.cy) * Math.min(1, dt * 4);
      p.cz += (tz - p.cz) * Math.min(1, dt * 4);

      p.excite = Math.max(0, p.excite - dt * 1.6);

      // ── project to 2D (rotate then perspective) ──
      // rotate around Y then X
      let x = p.cx * cosY - p.cz * sinY;
      let z = p.cx * sinY + p.cz * cosY;
      let y = p.cy * cosX - z * sinX;
      z = p.cy * sinX + z * cosX;
      const persp = 1 / (1 + z * 0.0018);
      const sx = cx + x * persp;
      const sy = cy + y * persp;

      // depth: 0 front, 1 back → drives occlusion (more below) + dimming
      p.depth = clamp((z / (fieldR * 2)) + 0.5, 0, 1);

      // ── occlusion: bright nodes pass in FRONT of dim ones. We fake this by
      //    letting excited/front nodes paint over; back/dull nodes are faint.
      const frontness = 1 - p.depth;

      // temperature: base + phase warmth + excitation + cluster glow
      p.temp = clamp(
        0.42 + this.sWarmth * 0.3 + p.excite * 0.6 + (cl ? cl.life * 0.35 : 0) + this.beat * 0.08,
        0, 1.5
      );

      const bright = p.temp * (0.55 + frontness * 1.1) * (1 - su.dim);
      if (bright <= 0.04) continue;
      const size = (1.0 + p.temp * 2.2 + p.excite * 1.6) * persp;

      // color: persona tint, warmed by temperature, cooled when submerged
      const rr = this.tint[0] * (0.6 + p.temp * 0.6);
      const gg = this.tint[1] * (0.7 + p.temp * 0.5);
      const bb = this.tint[2] * (0.75 + (1 - p.temp) * 0.3);
      const a = clamp(bright, 0, 1);

      // bright node = a hot point with a small halo
      ctx.fillStyle = `rgba(${rr | 0},${gg | 0},${bb | 0},${a.toFixed(3)})`;
      ctx.beginPath();
      ctx.arc(sx, sy, size, 0, Math.PI * 2);
      ctx.fill();
      if (p.temp > 0.6) {
        ctx.fillStyle = `rgba(${Math.min(255, rr * 1.4) | 0},${Math.min(255, gg * 1.4) | 0},${bb | 0},${(a * 0.25).toFixed(3)})`;
        ctx.beginPath();
        ctx.arc(sx, sy, size * 2.6, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    // ── connections: thread-lit reasoning lines inside + across the field ──
    this.drawConnections(ctx, cx, cy, fieldR, cosY, sinY, cosX, sinX, thinkMix, t);

    // ── field aura: a single broad faint halo (never a neon cloud) ──
    const aura = ctx.createRadialGradient(cx, cy, fieldR * 0.2, cx, cy, fieldR * 1.35);
    aura.addColorStop(0, `rgba(${this.tint[0] | 0},${this.tint[1] | 0},${this.tint[2] | 0},0)`);
    aura.addColorStop(0.75, `rgba(${this.tint[0] | 0},${this.tint[1] | 0},${this.tint[2] | 0},${(0.05 + this.beat * 0.03).toFixed(3)})`);
    aura.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = aura;
    ctx.fillRect(0, 0, W, H);

    ctx.globalCompositeOperation = "source-over";
  }

  // ── clusters: internal constellation structures that form during THINKING ──
  private stepClusters(s: FieldState, dt: number, thinking: boolean, t: number) {
    // during THINKING the field partially dissolves into a living graph of
    // clusters; otherwise they dissolve back into the sphere.
    const target = thinking ? 1 : 0;
    for (let c = 0; c < this.clusters.length; c++) {
      const cl = this.clusters[c];
      const want = target * (0.5 + 0.5 * Math.sin(t * 0.5 + cl.ph));
      cl.life += (clamp(want, 0, 1) - cl.life) * Math.min(1, dt * 2.2);
      // anchor slowly wanders inside the field (an idea moving through a mind)
      const r = 0.55;
      cl.x = Math.cos(t * 0.23 + cl.ph) * r * Math.sin(cl.ph * 2);
      cl.y = Math.sin(t * 0.19 + cl.ph * 1.3) * r;
      cl.z = Math.sin(t * 0.17 + cl.ph * 0.7) * r;
      // assign members once (stable subset per cluster)
      if (cl.members.length === 0) {
        const share = Math.floor(this.count / this.clusters.length / 2);
        for (let m = 0; m < share; m++) {
          cl.members.push(Math.floor(hash(c * 91 + m * 7.7) * this.count));
        }
      }
    }
  }

  private nodeCluster(i: number): Cluster | null {
    for (const cl of this.clusters) {
      if (cl.life > 0.02 && cl.members.indexOf(i) !== -1) return cl;
    }
    return null;
  }

  // ── connections: bright-nearby reasoning threads ──
  private drawConnections(
    ctx: CanvasRenderingContext2D,
    cx: number, cy: number, fieldR: number,
    cosY: number, sinY: number, cosX: number, sinX: number,
    thinkMix: number, t: number
  ) {
    // Only connect a sparse set (every 9th node) to keep it a constellation,
    // not a hairball. Lines link near nodes; brighter when both are excited.
    const step = 9;
    const n = this.nodes.length;
    const maxD2 = (fieldR * 0.45) ** 2;
    const lineAlpha = 0.10 + thinkMix * 0.22; // graph becomes legible while thinking
    if (lineAlpha < 0.04) return;
    ctx.lineWidth = 1;
    for (let i = 0; i < n; i += step) {
      const a = this.nodes[i];
      if (a.temp < 0.4) continue;
      // project a
      let ax = a.cx * cosY - a.cz * sinY;
      let az = a.cx * sinY + a.cz * cosY;
      let ay = a.cy * cosX - az * sinX;
      const ap = 1 / (1 + az * 0.0018);
      const sx1 = cx + ax * ap, sy1 = cy + ay * ap;
      for (let j = i + step; j < Math.min(i + step * 4, n); j += step) {
        const b = this.nodes[j];
        if (b.temp < 0.4) continue;
        const dx = a.cx - b.cx, dy = a.cy - b.cy, dz = a.cz - b.cz;
        const d2 = dx * dx + dy * dy + dz * dz;
        if (d2 > maxD2) continue;
        let bx = b.cx * cosY - b.cz * sinY;
        let bz = b.cx * sinY + b.cz * cosY;
        let by = b.cy * cosX - bz * sinX;
        const bp = 1 / (1 + bz * 0.0018);
        const sx2 = cx + bx * bp, sy2 = cy + by * bp;
        const excite = (a.excite + b.excite) * 0.5;
        const al = lineAlpha * (1 - d2 / maxD2) * (0.5 + excite);
        if (al < 0.015) continue;
        ctx.strokeStyle = `rgba(${this.tint[0] | 0},${this.tint[1] | 0},${this.tint[2] | 0},${al.toFixed(3)})`;
        ctx.beginPath();
        ctx.moveTo(sx1, sy1);
        ctx.lineTo(sx2, sy2);
        ctx.stroke();
      }
    }
  }
}

// ─── tiny deterministic utils ────────────────────────────────────────────────

let _hseed = 1;
function hash(x: number): number {
  // deterministic, returns 0..1
  const s = Math.sin(x * 127.1 + _hseed * 311.7) * 43758.5453;
  return s - Math.floor(s);
}
export function setFieldSeed(seed: number) { _hseed = seed; }
function clamp(v: number, lo: number, hi: number) { return v < lo ? lo : v > hi ? hi : v; }
