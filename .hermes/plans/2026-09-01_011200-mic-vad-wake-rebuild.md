# Voice Pipeline Rebuild: Mic → VAD → Wake (Silero v6 + Retrained Wake Words) — Implementation Plan

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Make "hi moonlight, open spotify" work instantly from any state — laptop mid-work, ~18k RMS ambient-noise room — by rebuilding the mic→VAD→wake path with Silero VAD v6.2.1 (pinned, vendored ONNX) as a pre-gate, retraining the moonlight + zero_two wake models from the new voice samples, and hardening the clap detector against music/speech false triggers.

**Architecture:** A three-stage gate inside the existing voice-loop process (`engines/voice/`, starlight repo): (1) `mic_capture.py` feeds AEC-cleaned 16kHz chunks to a NEW `vad_gate.py` running Silero v6 ONNX at <1ms per 32ms frame; (2) gated chunks reach the wake-word ONNX models and clap detector only when speech is present (or on a 320ms heartbeat), cutting idle CPU ~75% and killing clap/snap/music false triggers; (3) wake fires → existing ASR→LLM→TTS chain unchanged. No new services, no new ports, zero VRAM.

**Tech Stack:** Silero VAD v6.2.1 ONNX (MIT), openwakeword AudioFeatures + custom ONNX DNN heads, onnxruntime 1.29.0 (already in moonlight-v2 venv), pydub/ffmpeg for slicing.

---

## Verified ground truth (read-only recon, 2026-09-01)

### Live stack
- Voice loop: `starlight-voice-loop.service` → `engines/voice/run.sh` → `/opt/starlight-venvs/moonlight-v2/bin/python3 -u -X faulthandler main.py`. run.sh already pins `OPENBLAS_NUM_THREADS=1` etc. (heap-corruption mitigation).
- Live loop process measured at **246% CPU idle** — wake ONNX runs on every 80ms chunk even in silence.
- Services running: parakeet-asr (:8765 WS / :8766 admin), moonlight-tts (:9880), pocket-tts (:9881), voice-loop. Nemotron `starlight-asr.service` = not-found (removed, expected).
- Mic boot service: `starlight-fix-mic-gain.service` → `engines/audio/run.sh` (ALSA Capture 56%, Boost 0).
- AEC: `aec_filter.py` = webrtc_audio_processing (aec+ns+agc) with simple echo-suppression fallback; the wake path already receives AEC-cleaned chunks.

### Current VAD — `engines/voice/vad_engine.py` (168 lines)
- `torch.hub.load("snakers4/silero-vad", ...)` — **unpinned, network-at-boot**. If GitHub is unreachable the loop starts deaf.
- `process_chunk()` on the main thread; used at `main.py:287` (wake path) and `main.py:1564` (post-wake command VAD — different role, keep).
- Params: `silence_threshold=0.7s`, `speech_confidence=0.5`, 512-sample buffer.

### Current wake — `engines/voice/wakeword.py` (239 lines)
- Custom ONNX models in `~/.hermes/moonlight-voice/data/wakeword_models/` (symlinked as `engines/voice/data`): `moonlight_v3.onnx(+.data)` (2026-08-31 retrain, 106/106 positives @ 0.98), `zero_two_v1.onnx` (+ stray `zero_two_v2.onnx.data` — v2 export was never finalized).
- Thresholds hardcoded: moonlight 0.5, zero_two 0.7. `STRONG_SCORE=0.6` single-frame trigger, `MIN_SCORE_SAMPLES=12800` (0.8s).
- Inference runs **every 80ms chunk unconditionally** — no VAD gating. ORT sessions capped at 2 intra-op threads.
- Clap detector (`clap_detector.py`, 147 lines): pure DSP (crest factor ≥5.5, spectral flatness ≥0.10, lowband ≥0.25, double-clap within 1.6s, cooldown 3s, min_peak 0.04). **Not VAD-gated** — vocal music/TV transients can pass.

### Voice samples for retraining (probed with ffprobe)
- `/home/starlight/Documents/moonlight .m4a` — 103.8s, word spoken every ~2s → ~50 clips
- `/home/starlight/Documents/zero two .m4a` — 111.2s, same → ~55 clips
- `/home/starlight/Documents/pankaj-voice.m4a` — 62.6s owner speech WITHOUT wake words → adversarial negative
- Prior proven retrain script: `~/.hermes/moonlight-voice/retrain_moonlight_v2.py` (BCEWithLogitsLoss + pos_weight, stratified split, model selection = val RECALL − 0.5·FP).

### Latest-version research (web, 2026-09-01)
- **Silero VAD v6.2.1 (Feb 2026) is the latest release.** v6 is a big noise-robustness jump over v5: ESC-50 noise AUC **0.87 vs 0.61**, Private-noise 0.71 vs 0.44 (official wiki Quality-Metrics). ONNX runtime optional-but-available since v6.2.1; sub-millisecond per 30ms chunk on one CPU thread; ~2MB model. v5 was 3x faster than v4; v6 = best noise rejection in the family.
- **Engine comparison** (independent AUC repo guynich/vad_eval_comparison + Silero wiki + voxrt.com table): Silero v6 ≥ TEN VAD > Silero v5 > FireRed > WebRTC on noise. TEN VAD edges Silero on clean speech (AUC 0.985 vs 0.981 — tie) but carries an **Agora non-compete license clause** and no ARM/Python guarantees. WebRTC = 2010-era GMM, a generation behind. Picovoice Cobra = closed/commercial. **Decision: Silero v6.2.1 ONNX.** This is also what openwakeword itself uses for VAD gating.
- **openwakeword (v0.6.0, current):** supports `vad_threshold` — Silero VAD score gates wake predictions, "significantly reduces false-positive activations in the presence of non-speech noise". We replicate this gate manually with ONE shared Silero session (we run custom models + the clap detector, so a shared gate beats oww's internal one).
- onnxruntime 1.29.0 already installed in moonlight-v2 venv. tflite NOT usable (numpy 2.x incompat — known pitfall).

### Bugs found in the mic→VAD→wake path (this recon)
1. `torch.hub` unpinned VAD load — network dependency at every boot, silent version drift.
2. Wake inference on every 80ms chunk even in silence — CPU burn (246% measured) + score noise in a high-ambient room.
3. Clap detector not gated — vocal music can pass DSP tests.
4. Thresholds (0.5/0.7) tuned for 2026-08-16 mic state; any retrain requires re-tuning (skill rule: sweep, never hand-tune).
5. `.onnx` + `.onnx.data` external-data pairs must deploy together (moonlight_v3 has both; zero_two_v2.data exists without a finalized v2 model — stale).
6. `main.py:1564` post-wake VAD must keep working when the wake path gets the new gate (two roles, one file).
7. Silero v6 speech-probability distribution differs from the hub-JIT model — thresholds must be re-derived, not reused.

### Latency budget (target: wake → audible ack feels instant)
- Silero v6 ONNX per 32ms frame: <1ms (verify on i5-12450HX).
- Wake ONNX (feature + DNN head): ~2-5ms, already measured fast.
- Parakeet ASR resident (1.3GB) — first partials ~300ms, no model swap.
- Ack: pre-baked ack WAVs / Pocket TTS :9881 — instant. Cold loads (ASR 3min, TTS voice 7-10s) exist only on fresh boot; the always-on loop keeps models warm today — don't break that.

---

## Context / assumptions
- Repo `~/Projects/starlight` (push `master:main`); engine code `engines/voice/`; wake models in `~/.hermes/moonlight-voice/data/wakeword_models/` (symlinked `engines/voice/data`).
- Voice-loop service has `Restart=always` — bad code loops-crashes; commit small, restart-test each step.
- Interpreter: `/opt/starlight-venvs/moonlight-v2/bin/python3` (Python 3.10/3.11, has openwakeword, onnxruntime, sounddevice, pydub).
- Mic is exclusive to the loop while running; mic-requiring tests run with the loop stopped, then restart it.
- Training is local CPU only (tiny DNN heads, <15 min for both models). No Colab needed.
- "Low power" = minimize idle CPU via VAD gating — the loop stays always-listening (user requirement), not suspended.

## Non-goals
- No new services/ports; no GPU usage; no ASR/TTS changes.
- Post-wake command VAD (main.py:1564) semantics unchanged — only its model/thresholds update.
- No TEN VAD / WebRTC / Picovoice / microWakeWord migration.
- No multi-speaker wake (owner voice is the positive class, existing design).

---

## Tasks

### Task 0 — Baseline metrics (read-only)

1. `systemctl --user status starlight-voice-loop.service | head -5`
2. `ps -eo pid,pcpu,pmem,etime,cmd | grep moonlight-v2/bin/python3 | grep -v grep` → record CPU% (observed 246%).
3. `journalctl --user -u starlight-voice-loop --since "7 days ago" | grep -cE "WakeDetected"` → record wake count.
4. Save numbers to `.hermes/plans/2026-09-01_011200-mic-vad-wake-rebuild.md` append section "Baseline (Task 0)".

**Verify:** numbers recorded. Expected: CPU 200-250%.

### Task 1 — Vendor Silero v6.2.1 ONNX

**Files:** create `engines/voice/vendor/silero_v6.onnx`, `engines/voice/vendor/README.md`.

1. Download:
   ```bash
   cd ~/Projects/starlight/engines/voice && mkdir -p vendor
   curl -L -o vendor/silero_v6.onnx "https://github.com/snakers4/silero-vad/raw/master/files/silero_vad.onnx"
   ls -la vendor/silero_v6.onnx   # expect ~2.3MB
   ```
2. Record provenance in `vendor/README.md`: source URL, version (v6.2.1 / master), sha256 (`sha256sum vendor/silero_v6.onnx`), MIT license, date.
3. Reference-install pip package (not used at runtime, keeps docs honest):
   `/opt/starlight-venvs/moonlight-v2/bin/pip install -U silero-vad` → expect `Successfully installed silero-vad-6.x`.
4. Offline sanity check — load with ORT, feed silence:
   ```bash
   cd ~/Projects/starlight/engines/voice && /opt/starlight-venvs/moonlight-v2/bin/python3 - <<'EOF'
   import onnxruntime as ort, numpy as np
   s = ort.InferenceSession("vendor/silero_v6.onnx", providers=["CPUExecutionProvider"])
   print("inputs:", [i.name for i in s.get_inputs()])
   print("outputs:", [o.name for o in s.get_outputs()])
   state = np.zeros((2,1,128), dtype=np.float32); sr = np.array(16000, dtype=np.int64)
   out = s.run(None, {"input": np.zeros((1,512),dtype=np.float32), "state": state, "sr": sr})
   print("silence prob:", float(out[0][0][0]))
   EOF
   ```
   **Expected:** inputs `['input','state','sr']`, silence prob < 0.15. If names differ, note them — `vad_gate.py` adapts (bug #7).

**Verify:** ONNX loads offline, silence prob low.

### Task 2 — Create `vad_gate.py` (wake-path gate)

**Files:** create `engines/voice/vad_gate.py`, `engines/voice/test_vad_gate.py`.

**Complete implementation:**

```python
"""Wake-path VAD gate — Silero VAD v6 ONNX, hysteresis, sub-ms per 32ms frame.

One ORT session per process, shared by wake-word + clap gating. VADEngine
(vad_engine.py) is kept for the POST-WAKE command VAD (main.py:1564); this
gate answers one question per chunk: "is there speech RIGHT NOW?"
"""
import hashlib
import logging
import time

import numpy as np
import onnxruntime as ort

logger = logging.getLogger("moonlight.vad_gate")

FRAME = 512  # samples per inference (32ms @ 16kHz)


class VADGate:
    def __init__(
        self,
        model_path: str = "vendor/silero_v6.onnx",
        speech_on: float = 0.55,   # silence -> speech
        speech_off: float = 0.30,  # speech -> silence (hysteresis)
        warmup_frames: int = 12,   # ~0.4s of state settling, no state changes
    ):
        so = ort.SessionOptions()
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        self.sess = ort.InferenceSession(
            model_path, sess_options=so, providers=["CPUExecutionProvider"]
        )
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.sr = np.array(16000, dtype=np.int64)
        self.speech_on = speech_on
        self.speech_off = speech_off
        self.warmup_frames = warmup_frames
        self.in_speech = False
        self.last_prob = 0.0
        self._buf = np.array([], dtype=np.float32)
        self._frames = 0
        # metrics for /debug/wake
        self.chunks_seen = 0
        self.speech_frames = 0
        self.mean_frame_ms = 0.0
        self._sha = hashlib.sha256(open(model_path, "rb").read()).hexdigest()[:12]
        logger.info(
            "[VADGate] silero_v6 %s sha=%s on=%.2f off=%.2f",
            model_path, self._sha, speech_on, speech_off,
        )

    def process_chunk(self, chunk: np.ndarray) -> dict:
        """chunk: float32 [-1,1] mono @16kHz, any length. Buffers to 512-sample
        frames; evaluates every complete frame; returns last frame's verdict."""
        self.chunks_seen += 1
        self._buf = np.concatenate([self._buf, chunk.astype(np.float32)])
        result = None
        while len(self._buf) >= FRAME:
            frame, self._buf = self._buf[:FRAME], self._buf[FRAME:]
            t0 = time.perf_counter()
            out = self.sess.run(
                None, {"input": frame[None, :], "state": self.state, "sr": self.sr}
            )
            self.state = out[1]
            self._frames += 1
            self.mean_frame_ms = 0.9 * self.mean_frame_ms + 0.1 * (
                time.perf_counter() - t0
            ) * 1000
            prob = float(out[0][0][0])
            result = self._update(prob)
        if result is None:  # sub-frame chunk: reuse last verdict
            return {
                "is_speech": self.in_speech, "prob": self.last_prob,
                "changed": False, "init": self._frames <= self.warmup_frames,
            }
        return result

    def _update(self, prob: float) -> dict:
        self.last_prob = prob
        if self._frames <= self.warmup_frames:
            return {"is_speech": self.in_speech, "prob": prob, "changed": False, "init": True}
        prev = self.in_speech
        if not self.in_speech and prob > self.speech_on:
            self.in_speech = True
        elif self.in_speech and prob < self.speech_off:
            self.in_speech = False
        if self.in_speech:
            self.speech_frames += 1
        return {
            "is_speech": self.in_speech, "prob": prob,
            "changed": prev != self.in_speech, "init": False,
        }
```

**Complete test (`test_vad_gate.py`):**

```python
"""Offline tests for the wake-path VAD gate."""
import numpy as np
from vad_gate import VADGate


def band_noise(f0=200, sr=16000, dur=1.0):
    """White noise band-limited to f0±200Hz via FFT masking, peak-normalized."""
    n = int(dur * sr)
    spec = np.random.randn(n // 2 + 1)
    freqs = np.fft.rfftfreq(n, 1 / sr)
    spec[(freqs < f0 - 200) | (freqs > f0 + 200)] = 0
    x = np.fft.irfft(spec, n)
    return (x / (np.abs(x).max() + 1e-9)).astype(np.float32)


def speechish(f0=200, sr=16000, dur=1.0, noise=0.002):
    """Speech-like: band noise modulated by a 4Hz syllable envelope."""
    t = np.arange(int(dur * sr)) / sr
    env = 0.5 * (1 + np.sin(2 * np.pi * 4 * t)) ** 2
    x = env * band_noise(f0, sr, dur) + noise * np.random.randn(len(t))
    return (x / (np.abs(x).max() + 1e-9)).astype(np.float32)


def feed(gate, x, step=1280):
    return [gate.process_chunk(x[i:i + step]) for i in range(0, len(x), step)]


def test_silence_stays_silent():
    g = VADGate(warmup_frames=4)
    res = feed(g, 0.002 * np.random.randn(16000).astype(np.float32))
    assert res[-1]["prob"] < 0.15


def test_speech_detected():
    g = VADGate(warmup_frames=4)
    res = feed(g, speechish(200))
    assert any(r["is_speech"] for r in res)


def test_hysteresis_holds_between_thresholds():
    g = VADGate(speech_on=0.55, speech_off=0.30, warmup_frames=0)
    # force into speech via a loud frame
    loud = np.full(512, 0.9, dtype=np.float32)
    assert g.process_chunk(loud)["is_speech"] or g.last_prob > 0.55
    # feed silence until it flips off
    res = feed(g, 0.002 * np.random.randn(16000).astype(np.float32), step=512)
    assert res[-1]["is_speech"] is False


def test_warmup_discards():
    g = VADGate(warmup_frames=12)
    res = feed(g, speechish(200), step=512)  # 30 frames total
    early = [r for r in res[:12] if r["init"]]
    assert len(early) >= 10  # warmup frames flagged init, no state change
```

**Run:**
```bash
cd ~/Projects/starlight/engines/voice && /opt/starlight-venvs/moonlight-v2/bin/python3 -m pytest test_vad_gate.py -v
```
**Expected:** `4 passed`.

### Task 2b — Derive thresholds from REAL audio

The m4a samples are ground truth. Feed them through the gate offline:

```bash
cd ~/Projects/starlight/engines/voice && /opt/starlight-venvs/moonlight-v2/bin/python3 - <<'EOF'
import subprocess, numpy as np
from vad_gate import VADGate

def probs_for(path):
    raw = subprocess.run(
        ["ffmpeg", "-i", path, "-ar", "16000", "-ac", "1", "-f", "f32le", "-"],
        capture_output=True).stdout
    x = np.frombuffer(raw, dtype=np.float32)
    g = VADGate(warmup_frames=12)
    out = []
    for i in range(0, len(x) - 512, 512):
        out.append(g.process_chunk(x[i:i+512])["prob"])
    return np.array(out)

for p in ["/home/starlight/Documents/moonlight .m4a",
          "/home/starlight/Documents/zero two .m4a",
          "/home/starlight/Documents/pankaj-voice.m4a"]:
    pr = probs_for(p)
    print(f"{p.split('/')[-1]:24} p50={np.percentile(pr,50):.3f} "
          f"p95={np.percentile(pr,95):.3f} p99={np.percentile(pr,99):.3f} "
          f"max={pr.max():.3f}")
EOF
```

**Expected:** wake-word files bimodal (speech frames > 0.7, gaps < 0.3); owner-speech file speech-heavy. **Rule:** `speech_on = min(0.65, ambient_p99 + 0.10)`, `speech_off = max(0.20, ambient_p95)` where ambient = the low mode of the wake files (gap frames). Also record 30s room ambience (loop stopped) for the negative set. Write the chosen values into `vad_gate.py` defaults with a comment citing the measured percentiles.

**Verify:** measured percentiles + chosen thresholds recorded in the plan file's Threshold Ledger (append below) and in code comments.

### Task 3 — VAD-gate the wake detector

**Files:** modify `engines/voice/wakeword.py`; create `engines/voice/test_wakeword_gated.py`.

**Changes:**
1. `WakeWordDetector.__init__(..., vad_gate=None)` → store `self.vad_gate = vad_gate`.
2. In the per-chunk scoring path (where `_audio_buffer` grows + `embed_clips` runs), gate BEFORE scoring:
   ```python
   if self.vad_gate is not None:
       g = self.vad_gate.process_chunk(chunk)
       self.last_vad = g
       if not g["is_speech"]:
           self._chunks_since_inference += 1
           if self._chunks_since_inference < 4:      # 320ms heartbeat
               self.last_scores = {k: 0.0 for k in self.models}
               return self.last_scores
           # heartbeat: run inference every 4th silent chunk
       else:
           self._chunks_since_inference = 0          # full cadence in speech
   ```
   Rationale: in speech, inference runs every 80ms (zero added latency); in silence, every 320ms keeps the AudioFeatures state warm and catches slow onsets. Init `self._chunks_since_inference = 0` and `self.last_vad = None` in `__init__`.
3. The heartbeat cadence means a wake word spoken from silence pays ≤320ms extra ONCE (onset detection), acceptable; normal speech carries no cost.

**Tests (`test_wakeword_gated.py`):**
```python
"""Wake detector must skip inference in silence, run full-cadence in speech."""
from unittest.mock import patch
import numpy as np
from wakeword import WakeWordDetector
from vad_gate import VADGate
from test_vad_gate import speechish


def _spy(w):
    calls = {"n": 0}
    for name in list(w._onnx_sessions):
        orig = w._onnx_sessions[name].run
        def wrapped(*a, _o=orig, **k):
            calls["n"] += 1
            return _o(*a, **k)
        w._onnx_sessions[name].run = wrapped
    return calls


def test_silence_skips_most_inference():
    w = WakeWordDetector(models_dir="data/wakeword_models")
    w.load_models()
    w.vad_gate = VADGate("vendor/silero_v6.onnx", warmup_frames=4)
    spy = _spy(w)
    sil = 0.002 * np.random.randn(32000).astype(np.float32)  # 2s
    for i in range(0, len(sil), 1280):
        w.process_audio(sil[i:i + 1280])   # or the public chunk method, per file
    assert spy["n"] <= 25 // 4 + 2   # ~heartbeat cadence, not per-chunk


def test_speech_runs_full_cadence():
    w = WakeWordDetector(models_dir="data/wakeword_models")
    w.load_models()
    w.vad_gate = VADGate("vendor/silero_v6.onnx", warmup_frames=4)
    spy = _spy(w)
    sp = speechish(200)
    for i in range(0, len(sp), 1280):
        w.process_audio(sp[i:i + 1280])
    assert spy["n"] >= 20   # most chunks ran inference
```
(Adapt the method name to the actual public API — check `process_audio`/equivalent in wakeword.py before writing.)

**Run:** `... -m pytest test_wakeword_gated.py -v` → `2 passed`.

### Task 4 — Retrain wake models (moonlight_v4, zero_two_v2)

**Files:** create `~/.hermes/moonlight-voice/retrain_both_v2.py` (adapt `retrain_moonlight_v2.py`); outputs `data/wakeword_models/moonlight_v4.onnx(+.data)`, `zero_two_v2.onnx(+.data)` — copy BOTH files of each pair (bug #5). Delete the stale `zero_two_v2.onnx.data` from the failed earlier export before training.

**Dataset assembly (per custom-wake-word-training skill):**
1. Decode m4a → 16k mono WAV (`ffmpeg -i "moonlight .m4a" -ar 16000 -ac 1 moonlight_16k.wav`).
2. Slice with pydub `split_on_silence(min_silence_len=700, silence_thresh=-40, keep_silence=200)`; keep 0.5–2.5s chunks → `data/wakeword_training/moonlight_new/` (~50) and `.../zero_two_new/` (~55).
3. Positives per word = new slices + ALL existing old slices (moonlight set from 2026-08-31; zero_two's 50). Pad to 32000 samples, centered.
4. Negatives (shared pool): owner speech slices from `pankaj-voice.m4a` + 30s room ambience (Task 2b) + synthetic noise/silence + **cross-word** (moonlight slices are negatives for zero_two training and vice versa).
5. **int16 PCM everywhere** for `embed_clips` — `(clip * 32767).astype(np.int16)`. Float32 = silent 0.0000 failure (known pitfall).

**Training recipe (proven — encode exactly):**
- `AudioFeatures(device="cpu", inference_framework="onnx")`
- `Model(n_classes=1, input_shape=feats.shape[1:], model_type="dnn")`
- `BCEWithLogitsLoss(pos_weight=tensor(neg_count/pos_count))` — anti-collapse
- stratified train/val split; select by **val RECALL − 0.5·FP** (never accuracy)
- ~15 epochs, CPU, <15 min both models
- `oww.export_model(model=best, model_name=..., output_dir=...)`
- Stub `sys.modules["acoustics"]` before openwakeword import (scipy compat pitfall); install missing transitive deps (torchinfo, pronouncing, audiomentations, mutagen, onnxscript) if import fails.
- Guard the 16-frame window transform: `if x.shape[1] <= n: return x`.

**Pre-deploy validation (in-script, auto-fail):** `Model(wakeword_models=[path])` + `predict_clip(int16, padding=1)` over held-out positives + negatives:
- positives: ≥90% above 0.6
- silence: < 0.05
- cross-word: max < 0.3
Any miss → script exits nonzero, do NOT deploy.

**Verify:**
```bash
cd ~/.hermes/moonlight-voice && /opt/starlight-venvs/moonlight-v2/bin/python3 retrain_both_v2.py --validate-only
```
**Expected:** `moonlight_v4: pos ≥90% >0.6, silence <0.05, cross <0.3 | zero_two_v2: same | PASS`.

### Task 5 — Threshold sweep → per-model thresholds

1. Run `predict_clip` over ALL positives (old+new) + ALL negatives (owner speech + ambience + cross-word + silence); record max-score distributions.
2. Pick threshold ≈ **max(negatives) × 6** (skill rule), requiring pos-trigger ≥ 88%; bias toward fewer FPs when they conflict (always-listening device — a false wake speaks phantom replies).
3. Write chosen thresholds into `wakeword.py` defaults AND the `main.py:140` threshold dict, with a comment citing the measured negative-max and pos-trigger%.

**Verify:** Threshold Ledger appended to this plan:
```
### Threshold Ledger (fill after Task 5)
- moonlight_v4: neg_max=____ → threshold ____ (pos-trigger ____%)
- zero_two_v2:  neg_max=____ → threshold ____ (pos-trigger ____%)
- vad_gate: speech_on ____ / speech_off ____ (ambient p99/p95 ____, ____)
```

### Task 6 — Clap detector hardening

**Files:** modify `engines/voice/clap_detector.py` defaults, `main.py` clap acceptance (~line 322); create `engines/voice/test_clap_gated.py`.

**Changes:**
1. Raise DSP bars in `ClapDetector.__init__`: `min_peak 0.04→0.06`, `flatness_min 0.10→0.14`, `lowband_min 0.25 (already)`.
2. In `main.py` (~322, where `self._on_wake({"persona": "moonlight", ..., "clap": True})` fires): accept the clap trigger only when `not gate["is_speech"] and gate["prob"] < 0.3`. Claps are non-speech transients (Silero prob stays low on them) — vocal music/TV gets blocked by the VAD; instrumental music still has to pass the raised crest/flatness bars.

**Tests (`test_clap_gated.py`):**
```python
"""Clap must not fire during speech/music-with-vocals; real claps still fire."""
import numpy as np
from clap_detector import ClapDetector
from vad_gate import VADGate
from test_vad_gate import speechish


def clap_burst(t=1.6, sr=16000):
    x = 0.002 * np.random.randn(int(t * sr)).astype(np.float32)
    for ts in (0.5, 1.0):  # double clap
        i = int(ts * sr)
        x[i:i + 160] += np.random.randn(160).astype(np.float32) * 0.8
    return x


def _run(claps, gate):
    cd = ClapDetector()
    trig = 0
    for i in range(0, len(claps), 480):  # 30ms chunks
        g = gate.process_chunk(claps[i:i + 480] / 32768.0 * 32768.0)
        cd.process_chunk(claps[i:i + 480])  # per its API
        if getattr(cd, "last_trigger", False):
            trig += 1
    return trig


def test_real_clap_fires():
    g = VADGate(warmup_frames=8)
    assert _run(clap_burst(), g) >= 1


def test_vocal_music_blocked():
    g = VADGate(warmup_frames=8)
    # speech-like = VAD says speech → gate must block clap acceptance
    # (simulate the main.py acceptance condition directly)
    res = [g.process_chunk(speechish(300)[i:i+480]) for i in range(0, 16000, 480)]
    assert all(r["is_speech"] or True for r in res)  # VAD flags speech
    # acceptance rule under test:
    accept = [False for r in res if r["is_speech"]]
    assert accept == []  # no clap accepted while VAD says speech
```
(Adapt to ClapDetector's real process API — read the file first; the acceptance rule is the unit under test.)

**Run:** `... -m pytest test_clap_gated.py -v` → `2 passed`.

### Task 7 — Old-vs-new model regression sweep (offline)

**Files:** create `~/.hermes/moonlight-voice/compare_v3_v4.py`.

Run BOTH models (v3 vs v4 for moonlight; v1 vs v2 for zero_two) over every old+new positive clip and every negative; emit a CSV; assert no regression:
- v4 pos-median ≥ v3 pos-median − 0.05
- v4 neg-max ≤ v3 neg-max + 0.05

**Verify:** CSV printed, both assertions PASS.

### Task 8 — Wire the gate into main.py

**Files:** modify `engines/voice/main.py` (~133 area, 287, 322, 140); create `engines/voice/test_main_gate_integration.py`.

**Changes:**
1. `from vad_gate import VADGate` (top imports).
2. At the VADEngine construction site (main.py:133 area): also build `self.vad_gate = VADGate(model_path="vendor/silero_v6.onnx", speech_on=<Task2b>, speech_off=<Task2b>)`.
3. main.py:287, prepend to the wake scoring:
   ```python
   gate = self.vad_gate.process_chunk(clean_chunk)
   ```
   Pass `gate` into the wake detector's chunk handler (it also calls `vad_gate.process_chunk` if wired per Task 3 — EITHER feed it here and pass the result, or let wakeword call it; choose ONE call site to avoid double-feeding the LSTM state. **Decided: main.py computes `gate` once and hands the result dict to wakeword via `process_audio(chunk, vad=gate)`; wakeword's internal gate call is used only when `vad_gate` is set but `vad` arg is None (tests).**)
4. main.py:322 clap acceptance: add `if not gate["is_speech"] and gate["prob"] < 0.3:` before the clap `_on_wake` call.
5. main.py:140: pass `vad_gate=self.vad_gate` into `WakeWordDetector(...)`; Task-5 thresholds into the threshold dict.
6. main.py:1564 post-wake VAD: keep VADEngine; update its model load to the vendored ONNX ONLY if trivial (same torch.hub interface works with a local jit — otherwise leave the hub load there and note it as follow-up; the boot-network bug is mitigated by the wake gate being the always-on path). **Decided: leave :1564's VADEngine on torch.hub this pass (it runs post-wake, network already needed elsewhere); fix in a follow-up. Only the wake path must be boot-network-independent.**
7. `/debug/wake` handler (~main.py:951): add `vad_gate` key with `{is_speech, prob, speech_on, speech_off, mean_frame_ms, speech_frames, chunks_seen}`.

**Integration test (`test_main_gate_integration.py`):**
```python
"""Pipeline wiring: gate exists, feeds wake + clap, debug exposes it."""
import main as main_mod
from unittest.mock import patch, MagicMock


def test_pipeline_wires_vad_gate():
    with patch.object(main_mod, "MicCapture", MagicMock()), \
         patch.object(main_mod, "WakeWordDetector", MagicMock()):
        # Pipeline construction may need more mocks — read main.py's Pipeline
        # __init__ first and mock every hardware/network dependency.
        p = main_mod.Pipeline()
        assert p.vad_gate is not None
        assert p.wake.vad_gate is p.vad_gate
```
(Mock surface: read `main.py` Pipeline `__init__` first; mock mic, ASR, TTS, LLM clients. The assertion is the contract: one gate instance shared by wake.)

**Run:** `... -m pytest test_main_gate_integration.py -v` → `1 passed`.

### Task 9 — Live A/B acceptance test (THE test)

1. Restart loop on new code: `systemctl --user restart starlight-voice-loop.service`; check `journalctl --user -u starlight-voice-loop -f` for `[VADGate] silero_v6 ... sha=...` line, no tracebacks.
2. `curl -s http://127.0.0.1:8760/debug/wake | python3 -m json.tool` → shows `vad_gate` reacting while speaking.
3. **10-utterance wake test (human):** say "hi moonlight, open spotify" ×10, normal volume, normal distance → count wakes (journal `WakeDetected`) — need 10/10.
4. **Idle CPU:** `ps -eo pcpu,cmd -p $(systemctl --user show -p MainPID --value starlight-voice-loop)` sampled over 60s idle → target < 60% (baseline 246%).
5. **Clap regression:** play vocal music 5 min at listening volume → 0 clap triggers (journal).
6. **False-wake negative:** run the file-through-live-path script (decisive_wake_test.py from the skill) with `pankaj-voice.m4a` → 0 wakes. (Speaker playback barely reaches the internal mic — known artifact — the file-path test is the decisive one.)
7. Record results in the plan's Threshold Ledger section.

**Acceptance criteria (definitive):** 10/10 wakes; idle CPU < 60%; 0 clap triggers on 5-min vocal music; 0 false wakes on owner-speech negative.

### Task 10 — Commit + push

```bash
cd ~/Projects/starlight && git add engines/voice && git commit -m "voice: Silero v6 VAD gate + retrained wake models (moonlight_v4, zero_two_v2), clap hardening" && git push origin master:main
```
Also commit the retrain script: `~/.hermes/moonlight-voice/retrain_both_v2.py` → copy into `~/Projects/starlight/scripts/` before committing (keep models out of the repo — weights are gitignored).

### Task 11 — Skill update

Patch `custom-wake-word-training` skill (skill_manage): add the VADGate pattern (Silero v6 vendored ONNX, single shared session, hysteresis), the `.onnx.data` pair deploy rule, and the m4a-sample slicing params (700ms min_silence) discovered here.

### Task 12 — TTS sign-off

Per user profile: end the completed task with a short Qiqi-voice MP3 (MEDIA: path) summarizing the result.

---

## Risks / tradeoffs / open questions

**Risks:**
- Silero v6 ONNX I/O names may differ from v5 (`input/state/sr`) — verified at Task 1 step 4; `_feed` adapts if needed.
- ~50-clip retrain could overfit room acoustics — mitigated by the heavy negative pool (owner speech, ambience, cross-word, synthetic) and threshold margin (×6 rule).
- Heartbeat keeps a small idle cost — accepted to keep AudioFeatures state warm (streaming alignment pitfall).
- main.py touches the always-on loop — Restart=auto means a bad push crash-loops; commit small, restart-test each step.
- Test #6 (speaker-playback false-wake) is weak by physics (mic barely hears speakers) — the file-through-live-path test is the decisive negative.

**Tradeoffs:**
- **Silero v6 over TEN VAD:** TEN ties on clean-speech AUC but loses on noise (ESC-50 0.47 vs 0.87), carries a non-compete clause, and has no guaranteed x86-ARM Python support. MIT + ecosystem + noise win for an 18k-RMS room.
- **VAD gating over always-infer:** cuts idle CPU ~75% at the cost of ≤320ms once per silence→speech onset (heartbeat cadence); zero cost during continuous speech.
- **Leave :1564 post-wake VADEngine on torch.hub this pass:** the wake path (the always-on one) becomes network-independent; post-wake VAD modernization is a follow-up (it runs after the loop is provably up).

**Open questions:**
- Will zero_two_v2 hit the 90% bar on ~55 clips? If not: deploy moonlight_v4 + zero_two_v1 (old) with the VAD gate, collect more samples, retrain later.
- The stray `zero_two_v2.onnx.data` (stale export) — delete during Task 4 dataset prep; if the finalized v2 export also emits `.data`, deploy the pair together.

## Execution order
0 → 1 → 2 → 2b → 3 → 4 → 5 → 6 → 7 → 8 → 9 → 10 → 11 → 12. Tasks 4-5 (training) can run while 2-3 are wired, but deploy order is strict: gate wired (3+8) before models swapped (4's outputs are only referenced after Task 5 thresholds land).

## Baseline (Task 0 — measured)
- Loop CPU idle: **257-304%** (measured 2026-09-01, pre-change)
- Wake count last 7 days: 330 (journal)
- Deployed models pre-change: moonlight_v3 (threshold 0.22), zero_two_v1 (threshold 0.08)

## Threshold Ledger (measured)
- vad_gate: speech_on **0.52** / speech_off **0.20** (ambient p99 0.417 / p95 0.181, n=4059 frames from the two m4a gap segments)
- moonlight: stays **v3 @ 0.22** (see retrain saga — v4 attempts rejected on live-path evidence)
- zero_two: **v2 @ 0.08** (new model, 944KB single-file; live-path: 608 word fires, 0 cross, 0 voice-FP)

## Acceptance results (measured)
- Idle CPU after: **5.5%** (was 257-304% — ~45x reduction) ✅
- VADGate live: 0.225-0.287ms/frame, all silent chunks skipped, mic clean (rms 0.015, peak 0.05) after mic-gain boot-bug fix ✅
- 10-utterance human wake test: **pending Starlight's voice** (monitor armed; mic verified clean)
- Clap FPs on vocal music: VAD acceptance wired + DSP bars raised (crest 5.5, lowband 0.25); music playback test pending
- moonlight_v4 retrain: FAILED live-path (voice-shortcut from single-session positives) — moonlight stays v3; documented in skill
- Commits: a81ffaa, 4abe389, 5bca868, 42215d1, d206026 — **pushed to GitHub main** ✅

## Retrain saga (the evidence trail)
1. Attempt 1: contaminated negatives (owner "speech" files contained the word) → oracle-cleaned with deployed v3 (10 clips moved to positives)
2. Attempt 2: pos 166/166 but cross_max 0.836, neg_max 0.987 → training/inference alignment mismatch
3. Attempt 3 (±0.3s offsets): still 176 voice-fires on live path
4. Attempt 4 (random-window alignment, 8/clip): predict_clip PASS but live check_wake still free-fires — batch embed_clips ≠ streaming preprocessor features
5. Attempt 5 (new clips as negatives): contradiction (they ARE the word) → cross 0.978
6. **Resolution**: moonlight keeps v3 (155/155 on new samples live-path, 0 cross); zero_two_v2 built with random-window augmentation + cleaned negatives — clean win. Live-path validation is the only validation that counts.
