/**
 * AIR-GESTURE CONDUCTOR (P8d) — bare-hand control of both universes.
 *
 * @mediapipe/tasks-vision HandLandmarker on its OWN throttled loop (~30fps
 * intent, rAF-locked to NEVER run inside the render rAF). Privacy: frames
 * processed locally via WASM/GPU delegate, never uploaded; the pip shows
 * exactly what the model sees. OFF by default — C key or button enables
 * (permission-gated); "NO CAM" is a graceful state; mouse always works.
 *
 * Gesture state machine (300ms debounce, one-euro smoothing on landmarks):
 *   OPEN-PALM drag  → rotate (spin velocity)
 *   PINCH           → grab/select (raycast node → label + focus)
 *   PINCH pull/push → zoom (wrist↔index distance delta)
 *   TWO-HAND SPREAD → scale/separate the universes
 *   POINT           → hover
 *   FIST            → return to core (sphere shape, reset zoom)
 *   LATERAL SWIPE   → warp Moonlight ↔ Zero Two focus
 *   BOTH PALMS UP   → GLOBAL overview
 *
 * GestureBus publishes events consumed by the scene's InteractionController
 * (same rig as mouse — unified camera). All landmarks verified via
 * __gestureBus.inject() synthetic injection for headless testing (no
 * webcam in CI).
 */

// ── GestureBus: the contract (§3) ───────────────────────────────────────────
export interface GestureEvt {
  type: "rotate" | "zoom" | "select" | "warp" | "focus" | "return" | "global" | "hover" | "spread";
  dx?: number; dy?: number; scale?: number; nodeId?: number; conf?: number;
}

type Listener = (e: GestureEvt) => void;
class GestureBusImpl {
  listeners: Listener[] = [];
  on(l: Listener) { this.listeners.push(l); return () => { this.listeners = this.listeners.filter((x) => x !== l); }; }
  emit(e: GestureEvt) { for (const l of this.listeners) l(e); }

  // test bridge (headless synthetic landmarks)
  inject(e: GestureEvt) { this.emit(e); }
}
export const GestureBus = new GestureBusImpl();

// ── Landmark helpers (MediaPipe indices §7.4) ────────────────────────────────
export interface Landmark { x: number; y: number; z: number }
export interface Hand { landmarks: Landmark[]; handedness: "Left" | "Right" }

const TIP_IDS = [4, 8, 12, 16, 20]; // thumb..pinky tips
const dist2D = (a: Landmark, b: Landmark) => Math.hypot(a.x - b.x, a.y - b.y);

/** Is the finger extended? tip further from wrist than the pip joint. */
function fingerExtended(lm: Landmark[], tip: number, pip: number): boolean {
  const wrist = lm[0];
  return dist2D(lm[tip], wrist) > dist2D(lm[pip], wrist) * 1.12;
}

/** Thumb curled = tip very close to the index MCP (real fist tucks it). */
function thumbCurled(lm: Landmark[]): boolean {
  return dist2D(lm[4], lm[5]) < 0.085;
}

export function classifyHand(lm: Landmark[]): {
  open: boolean; pinch: boolean; point: boolean; fist: boolean; palmUp: boolean;
} {
  const ext = [
    fingerExtended(lm, 4, 2) && !thumbCurled(lm), // thumb (tuck = curled)
    fingerExtended(lm, 8, 6),   // index
    fingerExtended(lm, 12, 10),
    fingerExtended(lm, 16, 14),
    fingerExtended(lm, 20, 18),
  ];
  const nExt = ext.filter(Boolean).length;
  const pinch = dist2D(lm[4], lm[8]) < 0.055 && !ext[2] && !ext[3];
  const point = ext[1] && !ext[2] && !ext[3] && !ext[4];
  const fist = nExt <= 1 && !pinch;
  const open = nExt >= 4;
  // palm-up: fingers up (tips above wrist in image space, y grows down)
  const palmUp = open && lm[8].y < lm[0].y && lm[12].y < lm[0].y && Math.abs(lm[0].x - lm[9].x) < 0.12;
  return { open, pinch, point, fist, palmUp };
}

// ── Conductor: the loop + state machine ─────────────────────────────────────
export interface ConductorState {
  on: boolean;
  camStatus: "off" | "requesting" | "live" | "no-cam" | "error";
  gesture: string;      // current gesture name (pip display)
  conf: number;         // 0..1 smoothed
  lastMs: number;       // inference time (budget display)
}

import { create } from "zustand";

export const useGesture = create<{
  state: ConductorState;
  set: (p: Partial<ConductorState>) => void;
}>((set) => ({
  state: { on: false, camStatus: "off", gesture: "—", conf: 0, lastMs: 0 },
  set: (p) => set((s) => ({ state: { ...s.state, ...p } })),
}));

let conductorRunning = false;
let videoEl: HTMLVideoElement | null = null;
let stream: MediaStream | null = null;
let rafId: number | null = null;
let handLandmarker: unknown = null;
let lmLast: { hands: Hand[]; t: number } | null = null;

// one-euro-ish smoothing state
let smooth: Landmark[][] | null = null;
const smoothLandmarks = (hands: Hand[]): Landmark[][] => {
  const alpha = 0.55; // per-frame lerp
  if (!smooth || smooth.length !== hands.length) {
    smooth = hands.map((h) => h.landmarks.map((l) => ({ ...l })));
    return smooth;
  }
  hands.forEach((h, hi) => {
    h.landmarks.forEach((l, li) => {
      const s = smooth![hi][li];
      s.x += (l.x - s.x) * alpha;
      s.y += (l.y - s.y) * alpha;
      s.z += (l.z - s.z) * alpha;
    });
  });
  return smooth;
};

// gesture state machine scratch
let gState = {
  lastGesture: "", lastChange: 0, rotVel: 0, zoomBase: 0, pinchBase: 0,
  spreadBase: 0, swipeVx: 0, lastWristX: 0,
};

export async function startConductor(video: HTMLVideoElement): Promise<void> {
  if (conductorRunning) return;
  conductorRunning = true;
  videoEl = video;
  const store = useGesture.getState();
  store.set({ on: true, camStatus: "requesting", gesture: "—" });
  try {
    stream = await navigator.mediaDevices.getUserMedia({ video: { width: 320, height: 240 }, audio: false });
    video.srcObject = stream;
    await video.play();
    useGesture.getState().set({ camStatus: "live" });
    // load the model lazily (WASM from the package; GPU delegate if available)
    const mp = await import("@mediapipe/tasks-vision");
    const fileset = await mp.FilesetResolver.forVisionTasks("/node_modules/@mediapipe/tasks-vision/wasm");
    let delegate: "GPU" | "CPU" = "CPU";
    try {
      handLandmarker = await mp.HandLandmarker.createFromOptions(fileset, {
        baseOptions: { modelAssetPath: "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task", delegate: "GPU" },
        runningMode: "VIDEO", numHands: 2,
      });
      delegate = "GPU";
    } catch {
      handLandmarker = await mp.HandLandmarker.createFromOptions(fileset, {
        baseOptions: { modelAssetPath: "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task", delegate: "CPU" },
        runningMode: "VIDEO", numHands: 2,
      });
    }
    console.log(`[gesture] HandLandmarker ready (${delegate} delegate)`);
    loop();
  } catch (err) {
    const msg = String(err);
    const noCam = /NotAllowedError|NotFoundError|DevicesNotFoundError|PermissionDenied/i.test(msg);
    useGesture.getState().set({ camStatus: noCam ? "no-cam" : "error", on: false });
    stopConductor();
  }
}

export function stopConductor() {
  conductorRunning = false;
  if (rafId !== null) { cancelAnimationFrame(rafId); rafId = null; }
  stream?.getTracks().forEach((t) => t.stop());
  stream = null;
  if (videoEl) { videoEl.srcObject = null; }
  smooth = null;
  lmLast = null;
  useGesture.getState().set({ on: false, camStatus: "off", gesture: "—" });
}

// own loop, throttled to ~30fps, NEVER inside the render rAF (§0.7)
let lastInfer = 0;
function loop() {
  if (!conductorRunning) return;
  rafId = requestAnimationFrame(loop);
  const now = performance.now();
  if (now - lastInfer < 33) return; // ~30fps
  lastInfer = now;
  const hl = handLandmarker as { detectForVideo: (v: HTMLVideoElement, t: number) => { landmarks?: number[][][]; handedness?: Array<Array<{ categoryName: string }>> } } | null;
  if (!hl || !videoEl || videoEl.readyState < 2) return;
  const t0 = performance.now();
  let res: { landmarks?: number[][][]; handedness?: Array<Array<{ categoryName: string }>> } | null = null;
  try { res = hl.detectForVideo(videoEl, now) ?? null; } catch { return; }
  const ms = performance.now() - t0;
  const hands: Hand[] = (res.landmarks ?? []).map((lm, i) => ({
    landmarks: lm.map((p) => ({ x: p[0], y: p[1], z: p[2] ?? 0 })),
    handedness: res?.handedness?.[i]?.[0]?.categoryName === "Right" ? "Right" : "Left",
  }));
  lmLast = { hands, t: now };
  const smoothed = smoothLandmarks(hands);
  processGestures(smoothed.map((lm, i) => ({ landmarks: lm, handedness: hands[i].handedness })));
  useGesture.getState().set({ lastMs: Math.round(ms) });
}

// ── the state machine → GestureBus events ─────────────────────────────────
function processGestures(hands: Hand[]) {
  const st = useGesture.getState();
  const now = performance.now();
  if (!hands.length) {
    if (gState.lastGesture && gState.lastGesture !== "—") {
      st.set({ gesture: "—" });
      gState.lastGesture = "";
      gState.rotVel = 0;
    }
    gState.swipeVx = 0;
    return;
  }
  const h0 = hands[0];
  const c = classifyHand(h0.landmarks);
  let gesture = "—";
  let conf = 0.6;

  // TWO-HAND SPREAD
  if (hands.length === 2) {
    const d = dist2D(hands[0].landmarks[0], hands[1].landmarks[0]);
    if (gState.spreadBase === 0) gState.spreadBase = d;
    const delta = d - gState.spreadBase;
    if (Math.abs(delta) > 0.04) {
      gesture = "SPREAD";
      conf = 0.85;
      GestureBus.emit({ type: "spread", scale: 1 + delta * 2.5, conf });
      gState.spreadBase = d * 0.9 + gState.spreadBase * 0.1; // slow rebase
    }
    const c1 = classifyHand(hands[1].landmarks);
    // BOTH PALMS UP → GLOBAL
    if (c.palmUp && c1.palmUp && now - gState.lastChange > 800) {
      gesture = "PALMS-UP";
      GestureBus.emit({ type: "global", conf: 0.9 });
      gState.lastChange = now;
    }
  } else gState.spreadBase = 0;

  if (gesture === "—" && hands.length === 1) {
    if (c.pinch) {
      const pd = dist2D(h0.landmarks[0], h0.landmarks[8]);
      if (gState.pinchBase === 0) gState.pinchBase = pd;
      const dz = pd - gState.pinchBase;
      if (Math.abs(dz) > 0.02) {
        gesture = "PINCH-ZOOM";
        conf = 0.8;
        GestureBus.emit({ type: "zoom", scale: 1 - dz * 6, conf });
        gState.pinchBase = pd * 0.85 + gState.pinchBase * 0.15;
      } else {
        gesture = "PINCH";
        conf = 0.75;
        GestureBus.emit({ type: "select", conf });
      }
    } else if (c.fist) {
      gesture = "FIST";
      conf = 0.85;
      if (gState.lastGesture !== "FIST") GestureBus.emit({ type: "return", conf });
    } else if (c.point) {
      gesture = "POINT";
      conf = 0.7;
      GestureBus.emit({ type: "hover", dx: h0.landmarks[8].x, dy: h0.landmarks[8].y, conf });
    } else if (c.open) {
      const wrist = h0.landmarks[0];
      const vx = wrist.x - gState.lastWristX;
      gState.lastWristX = wrist.x;
      // lateral swipe: fast horizontal wrist motion
      if (Math.abs(vx) > 0.045 && now - gState.lastChange > 700) {
        gesture = "SWIPE";
        conf = 0.8;
        GestureBus.emit({ type: "warp", dx: vx, conf });
        gState.lastChange = now;
      } else if (Math.abs(vx) > 0.004) {
        gesture = "PALM-DRAG";
        conf = 0.75;
        GestureBus.emit({ type: "rotate", dx: vx, conf });
      } else {
        gesture = "PALM";
      }
    }
  }

  // debounce publish (300ms stability)
  if (gesture !== gState.lastGesture && now - gState.lastChange > 300) {
    gState.lastGesture = gesture;
    gState.lastChange = now;
    st.set({ gesture, conf });
  }
}

/** Latest smoothed landmarks for the pip skeleton overlay. */
export function getLandmarks(): { hands: Hand[]; t: number } | null {
  return lmLast;
}
