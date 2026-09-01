# TTS Kill-Switch + Mic-Freeze Fix + Pocket Fallback + ASR Optimization Plan

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Make wake work right now (the mic capture thread is FROZEN — root cause of "not responding"), give Starlight a real TTS on/off switch that survives the guardian auto-restarter, route voice replies through Pocket TTS while GPT-SoVITS is off, and confirm/optimize the ASR (VAD on CPU always-on → ASR resident in VRAM → instant transcription on wake).

**Architecture:** Four independent phases executed in user-priority order: (A) a `tts off/on` control path that stops `moonlight-tts.service` AND pauses `moonlight-guardian.timer` (the thing that resurrects it — proven juggler pattern from moonlight-tts-ops); (B) a capture watchdog in the voice loop that detects the PortAudio blocking-read freeze (observed live: `chunks_seen` frozen at 30587 for 3+ hours, service "active", UI bars dead) and restarts the loop, plus a `mic_stalled` state surfaced in `/debug/wake` + the voice UI; (C) a Pocket-TTS fallback in `voice_loop._tts_speak` (when GPT-SoVITS is off/unhealthy, POST to the Pocket adapter :9881 — same REST contract, CPU-only, instant); (D) ASR research + VRAM budget verification.

**Tech Stack:** systemd --user, Python (voice loop, switchboard CLI), React HUD (packages/hud), Pocket TTS adapter (:9881 → kyutai :9890), Parakeet-Unified EN 0.6B (:8765 GPU fp16).

---

## Verified ground truth (live recon 2026-09-01 09:40)

### THE wake-killer: mic capture thread frozen
- `/debug/wake` twice, 5s apart: `vad_gate.chunks_seen` **30587 → 30587 (FROZEN)**, `capture.chunks_per_sec: 0.0`, rms stale at 0.0073.
- Journal: last healthy CAPTURE line **05:31:16** (12.5 chunks/s), then ONE line at **08:51:55** with `chunks/s=0.0`, then nothing. The `_loop` thread is blocked inside `self.stream.read(native_chunk)` (`mic_capture.py:467`) — PortAudio blocking read that never returns. No exception, no crash → systemd shows "active", HTTP debug server (separate threads) still answers → UI shows frozen stale values.
- This explains EVERYTHING Starlight saw: "mic and zero two and moonlight vad bars not even move" — the numbers in `/debug/wake` are frozen because the audio thread is dead.
- Process: PID 3551117, 17 threads, service `active` since 04:40. The freeze began ~05:31 (immediately after a moonlight-tts restart — PipeWire/PortAudio re-negotiation is the suspected trigger; this box has a documented PortAudio+PipeWire heap-corruption history, `mic_capture.py:19-27`).
- `read_chunk` has NO timeout and NO watchdog. The stream is a plain `sd.InputStream` (PortAudio) on the analog mic.

### TTS auto-restart fight (Starlight's Ctrl+P story)
- `moonlight-guardian.timer` fires every **1 minute** (next 09:42:00, active — confirmed in list-timers): its service health-checks `:9880/health` and **restarts moonlight-tts whenever it's down**. Any manual stop (HUD GPU toggle, systemctl) is resurrected within ~60s. This is BY DESIGN (guardian skill) — but there is no "TTS off" mode that pauses the guardian.
- HUD: Ctrl+P is in `packages/hud` (hotkeys in `src/App.tsx:138-140` area, palette `src/hud/CommandPalette.tsx`, GPU panel `src/hud/Panels.tsx` — `connections.ts:186` reads `vitals.gpu.vram_used_mb`). Exact GPU-toggle handler must be pinned in Task A1.
- `cli/switchboard.py:594-600` already knows the resurrection problem: comments name `moonlight-guardian.timer` + `starlight-gpu-manager.timer` as units that "respawn what we just stopped", and lines ~671-686 implement a stop sequence ("stopping auto-restarters (guardian, watchdog, gpu-manager)" + `_kill_stray_gpu_procs`). There may already be a `starlight` CLI verb that does most of Task A — RECON FIRST (Task A1), don't rebuild what exists.

### Current stack state (all verified live)
- Services: voice-loop **active (but mic-frozen)**, moonlight-tts active (2.88GB), parakeet-asr active (1.32GB), pocket-tts **active** (:9881).
- Pocket adapter health: `{"engine":"pocket_adapter","backend":"http://127.0.0.1:9890/tts","voices":["alba","anna",...,"mi","qiqi",...,"zero_two"]}` — **pocket already has qiqi + zero_two + mi voices**. GPT-SoVITS :9880 is the only thing down when toggled off.
- GPU: 4230MiB used / 1575 free (moonlight-tts 2880 + parakeet 1322). With TTS off → ~1.4GB used, huge headroom.
- VADGate (built this morning): CPU ONNX, 0.2-0.5ms/frame — already exactly the "VAD always-on CPU" architecture Starlight wants. Zero code needed for that part; it just needs a working mic feed.
- ASR: Parakeet-Unified EN 0.6B, GPU fp16, 1.3GB, streaming WS :8765. Known skill fact: CPU int8 on this i5 is RTF 5-16 (NOT realtime) — GPU-resident fp16 is the only realtime path; do not move ASR to CPU.
- moonlight-tts had a separate 500-error zombie episode (05:30-09:24) — already healed by a clean restart at 09:24 (root cause was a stray 2.8GB process from isolated tests, not code). Not part of this plan.

---

## Current context / assumptions
- Repo: `~/Projects/starlight` (push `master:main`). Voice loop: `engines/voice/main.py` (:8760 HTTP, serves `/jarvis` voice UI), `voice_loop.py` (TTS calls), `mic_capture.py` (capture). CLI: `cli/switchboard.py` (`starlight` cmd). HUD: `packages/hud/`.
- The voice UI Starlight opened = `jarvis_ui.html` served by main.py at `:8760/jarvis` — polls `/debug/wake`, `/events`, `/last_result` every 400ms (lines 85-136). VAD/RMS bars read `capture.rms/peak` + `wake.last_scores`.
- LLM: OmniRouter :20128 (`Fastest` alias) — unchanged by this plan.
- Pocket workers: 26, includes the personas; adapter exposes :9881.
- User's desired flow after this plan: wake (mic fixed) → VAD (CPU, done) → ASR (GPU-resident parakeet, fast) → LLM → **Pocket TTS reply + text response visible in the voice UI panel**. GPT-SoVITS stays OFF until we fix it later.

## Non-goals
- No GPT-SoVITS debugging/repair (user: "we will fix it later").
- No ASR engine replacement unless research finds a clearly better low-VRAM EN option (Task D decides with data).
- No new services/ports; no changes to LLM.
- Do not touch the mic gain script or VADGate (both fixed this morning and verified).

---

## Phase A — TTS kill-switch (do FIRST per user)

### Task A1: Recon the exact toggle path (read-only)

```bash
grep -rn "Ctrl\|keydown" ~/Projects/starlight/packages/hud/src/App.tsx | head
grep -rn -i "gpu" ~/Projects/starlight/packages/hud/src/hud/Panels.tsx | head -20
sed -n '585,700p' ~/Projects/starlight/cli/switchboard.py
grep -n "def cmd_\|add_parser\|'tts'\|\"tts\"" ~/Projects/starlight/cli/switchboard.py | head -20
systemctl --user list-timers | grep -E "guardian|gpu-manager"
```
Record: (1) which HUD element Ctrl+P opens and what its GPU toggle calls; (2) whether switchboard already has a stop/off verb implementing the 594-600 resurrection-aware sequence; (3) whether `starlight-gpu-manager.timer` is active.

### Task A2: `starlight tts off|on|status` command (switchboard)

**Files:** modify `cli/switchboard.py`; test by running the command.

**Behavior (complete spec):**
- `starlight tts off`:
  1. `systemctl --user stop moonlight-guardian.timer` (kill the resurrect loop FIRST — proven order from moonlight-tts-ops juggler pattern)
  2. `systemctl --user stop moonlight-guardian.service` (if active)
  3. If `starlight-gpu-manager.timer` is active (A1 finding), stop it too
  4. `systemctl --user stop moonlight-tts.service`
  5. Write state file `/tmp/starlight_tts_mode` containing `off`
  6. Print confirmation + freed VRAM: parse `nvidia-smi --query-gpu=memory.free`
- `starlight tts on`:
  1. `systemctl --user start moonlight-tts.service`
  2. Poll `curl -sf http://127.0.0.1:9880/health` up to 60s; print voices when ok
  3. `systemctl --user start moonlight-guardian.timer` (re-arm guardian LAST)
  4. Write `on` to state file
- `starlight tts status`: state file + `is-active moonlight-tts` + guardian timer state + `:9880/health`.

**Code (add to switchboard, following its existing `_run` helper conventions):**
```python
def cmd_tts(self, args):
    """TTS kill-switch: stop GPT-SoVITS AND the guardian that resurrects it."""
    mode = getattr(args, "mode", "status")
    MODE_FILE = "/tmp/starlight_tts_mode"
    if mode == "off":
        # 1. stop auto-restarters FIRST (else they resurrect TTS within 60s)
        for unit in ("moonlight-guardian.timer", "moonlight-guardian.service",
                     "starlight-gpu-manager.timer", "starlight-gpu-manager.service"):
            self._run(f"systemctl --user stop {unit}", timeout=10)
        # 2. stop the engine
        self._run("systemctl --user stop moonlight-tts.service", timeout=30)
        open(MODE_FILE, "w").write("off")
        out, _, _ = self._run(
            "nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader",
            timeout=5)
        print(f"✓ TTS OFF — guardian paused. GPU now: {out.strip()}")
    elif mode == "on":
        self._run("systemctl --user start moonlight-tts.service", timeout=30)
        for _ in range(30):
            out, _, _ = self._run(
                "curl -sf -m 3 http://127.0.0.1:9880/health", timeout=5)
            if out and '"ok"' in out:
                break
            time.sleep(2)
        self._run("systemctl --user start moonlight-guardian.timer", timeout=10)
        open(MODE_FILE, "w").write("on")
        print(f"✓ TTS ON — {out.strip()}")
    else:  # status
        ...
```
(Adapt names to switchboard's real class/method/register pattern from A1; register `"tts"` in the CLI_COMMANDS tuple at `switchboard.py:62` area — check the tuple first, it gates dispatch.)

**Verify:**
```bash
starlight tts off && sleep 90 && systemctl --user is-active moonlight-tts.service
# Expected: "inactive" — stays dead past 90s (guardian paused). Re-run:
starlight tts on && curl -sf -m 3 http://127.0.0.1:9880/health
# Expected: {"status":"ok","voices_loaded":[...]}
```

### Task A3: HUD GPU toggle → the same path

**Files:** modify the GPU toggle handler found in A1 (likely `packages/hud/src/hud/Panels.tsx` or its store action), plus whatever endpoint it calls (engine `:8771` proxy or direct `starlight` CLI spawn).

**Behavior:** the GPU panel's TTS toggle now calls `starlight tts off`/`on` semantics (via the engine's `/engine/...` proxy if that's how the HUD talks, else via a new tiny endpoint on `engines/core/engine.py` that shells the same sequence). State comes back via the existing vitals poll (`connections.ts:186` gpu block) plus a `tts_mode` field if trivial to add. If A1 reveals the HUD toggle already runs a switchboard verb, just re-point that verb to Task A2's command.

**Verify:** press Ctrl+P → GPU → toggle TTS off in the HUD → engine stays off 2+ min, VRAM visibly drops in the panel; toggle on → health 200.

### Task A4: Commit
```bash
cd ~/Projects/starlight && git add cli/switchboard.py packages/hud/src engines/core
git commit -m "feat: TTS kill-switch (tts off/on) — pauses guardian, frees 2.9GB VRAM"
```

---

## Phase B — Capture-freeze fix (THE wake killer)

### Task B1: Capture staleness metric (TDD)

**Files:** modify `engines/voice/mic_capture.py` (`read_chunk`, line ~492 stat block), `engines/voice/main.py` (`/debug/wake` handler).

**RED test** (`engines/voice/test_capture_watchdog.py`):
```python
"""read_chunk updates _last_chunk_ts; watchdog reads staleness correctly."""
from mic_capture import AudioCapture

def test_last_chunk_ts_updates():
    c = AudioCapture.__new__(AudioCapture)   # no stream open
    c._last_chunk_ts = 0.0
    # simulate the stat block side-effect
    import time
    c._last_chunk_ts = time.time()
    assert c.last_chunk_age_s() < 0.1

def test_stale_detected():
    c = AudioCapture.__new__(AudioCapture)
    c._last_chunk_ts = time.time() - 30.0
    assert c.last_chunk_age_s() > 10
```
Run (expect FAIL — method doesn't exist): `cd ~/Projects/starlight/engines/voice && /opt/starlight-venvs/moonlight-v2/bin/python3 -m pytest test_capture_watchdog.py -q`

**GREEN implement:**
- `mic_capture.py __init__`: `self._last_chunk_ts = time.time()`
- In `read_chunk` right after `data, overflowed = self.stream.read(native_chunk)` (line 467): `self._last_chunk_ts = time.time()`
- New method:
```python
def last_chunk_age_s(self) -> float:
    """Seconds since the last successful chunk read (watchdog input)."""
    return time.time() - self._last_chunk_ts
```
- `/debug/wake` handler (main.py ~1115): add `"mic_age_s": round(PIPELINE.capture.last_chunk_age_s(), 1)` inside the capture/vad_gate payload.

**Verify:** `pytest test_capture_watchdog.py -q` → `2 passed`.

### Task B2: Capture watchdog thread (auto-restart on freeze)

**Files:** modify `engines/voice/main.py` (add watchdog thread next to the existing sysmon/asr_watchdog pattern — search `asr_watchdog` for the established restart idiom).

**Complete code (start alongside the other daemon threads in `main()`):**
```python
def _capture_watchdog():
    """PortAudio blocking-read freeze guard (2026-09-01).

    Observed: stream.read() on the analog mic can block FOREVER (3h+ freeze,
    service 'active', UI bars frozen). No exception fires, so systemd never
    restarts. This watchdog watches chunk staleness; a stale-but-claimed-
    running capture means the audio thread is wedged -> clean service restart
    (Restart=always refills it in seconds; conversation memory persists).
    """
    import subprocess
    while True:
        time.sleep(5)
        try:
            cap = PIPELINE.capture
            if not cap.running:
                continue
            age = cap.last_chunk_age_s()
            if age > 10.0:
                logger.error(
                    f"[CAPTURE-WD] mic frozen {age:.0f}s — restarting voice-loop")
                log_event("MicFrozenRestart", {"age_s": round(age, 1)})
                subprocess.run(
                    ["systemctl", "--user", "restart",
                     "starlight-voice-loop.service"],
                    timeout=30)
                return  # this process is being replaced; exit thread
        except Exception as e:
            logger.debug(f"[CAPTURE-WD] error: {e}")
```
Start: `threading.Thread(target=_capture_watchdog, daemon=True, name="capture-wd").start()` (mirror how sysmon is started in main.py — find with `grep -n "sysmon\|daemon=True" main.py | head`).

**Design note (why service-restart, not in-process stream reopen):** `mic_capture.py:19-27` documents that in-place PortAudio stream re-negotiation SIGABRTs the process; a clean restart is the only proven-safe recovery. 5s poll + 10s threshold = worst-case 15s outage vs 3-hour deafness.

**Verify (live):**
```bash
systemctl --user restart starlight-voice-loop.service && sleep 20
journalctl --user -u starlight-voice-loop -o cat --since "-30s" | grep -c CAPTURE
# Expected: >=3 (chunks flowing again at ~10-12/s)
curl -s http://127.0.0.1:8760/debug/wake | grep -o '"mic_age_s":[^,]*'
# Expected: "mic_age_s": 0.0-0.2 (fresh)
```

### Task B3: Voice UI shows MIC STALLED (not frozen bars)

**Files:** modify `engines/voice/jarvis_ui.html` (poll block lines 85-136).

**Change (complete):** inside `if(wake){...}` after `S.rms=...`:
```javascript
const micAge = (wake.vad_gate && wake.vad_gate.mic_age_s) || 0;  // or capture block per B1
if(micAge > 10){ setState('mic_stalled'); }
else if(speaking) setState('thinking');
```
And add a CSS class/state color for `mic_stalled` (red, label "MIC STALLED — watchdog will restart") following the existing `setState` mechanism in the file. If `mic_age_s` lands in the capture block instead of vad_gate, read from there.

**Verify:** `curl -s http://127.0.0.1:8760/jarvis | grep -c mic_stalled` → `>=1`; with the loop healthy, UI shows idle/listening (not stalled).

### Task B4: Commit
```bash
git add engines/voice && git commit -m "fix: capture freeze watchdog + mic_age_s telemetry + UI stalled state"
```

---

## Phase C — Pocket TTS fallback (replies while GPT-SoVITS is off)

### Task C1: Recon Pocket adapter contract (read-only)
```bash
curl -s http://127.0.0.1:9881/health
# find its server source:
systemctl --user cat pocket-tts.service | grep ExecStart
# then read the /say handler of that file; ALSO check voice_loop's current TTS call:
grep -n "9880\|/say\|_tts_speak\|tts_url" engines/voice/voice_loop.py | head
grep -rn "9890\|9881" engines/voice/*.py | head
```
Record: Pocket /say request+response shape (does `{text, voice, play}` work; what returns — wav bytes or JSON path), voice name map (qiqi/zero_two exist in its voices list — verify they synthesize), and the exact line in `voice_loop._tts_speak` where the URL is built.

### Task C2: TTS provider fallback in voice_loop

**Files:** modify `engines/voice/voice_loop.py` (`_tts_speak` / the /say POST site found in C1).

**Behavior spec:**
- Health probe memoized for 30s: `GET :9880/health` (2s timeout).
- If GPT-SoVITS healthy → current behavior unchanged (but it's OFF in our flow, so…).
- If unhealthy OR `/tmp/starlight_tts_mode` == "off" → POST to `http://127.0.0.1:9881/say` with the Pocket contract from C1; map voices: `qiqi→qiqi`, `mi/zero_two→zero_two` (both exist in Pocket's worker list — confirm exact ids in C1).
- Log every fallback once per minute max: `[TTS] GPT-SoVITS down → Pocket fallback`.
- If BOTH down → existing error path (event logged, reply text still lands in `/last_result` for the UI).

**Test (TDD):** `engines/voice/test_pocket_fallback.py` — mock both healths (down/down, up/down, down/up) with `unittest.mock.patch` on the URL-open helper; assert the request URL per case. Run with the moonlight-v2 venv pytest → `3 passed`.

### Task C3: End-to-end voice reply via Pocket (GPT-SoVITS stays OFF)

```bash
starlight tts off
sleep 90 && systemctl --user is-active moonlight-tts.service   # inactive
curl -s -X POST http://127.0.0.1:8760/wake/test -d '{"persona":"moonlight"}'
# speak a command at the mic OR use /chat:
curl -s -X POST http://127.0.0.1:8760/chat -d '{"text":"hey, say something","persona":"moonlight","speak":true,"wait":true}'
# Expected: response JSON with reply; journal shows [TTS] Pocket fallback; audio plays via pocket.
# UI: :8760/jarvis shows the response text (VoiceLoopComplete caption) — panel works without GPT-SoVITS.
```

### Task C4: Commit
```bash
git add engines/voice && git commit -m "feat: Pocket TTS fallback when GPT-SoVITS is down (voice replies stay instant, CPU-only)"
```

---

## Phase D — ASR research + optimization (VAD-CPU / ASR-VRAM doctrine)

### Task D1: Research (web, read-only)
Compare Parakeet-Unified EN 0.6B (current: 1.3GB fp16 GPU, 5.91% WER, streaming transducer) against current best low-VRAM EN ASR options:
- `web_search`: "parakeet unified 0.6b vs whisper large-v3-turbo vs moonshine streaming ASR 2026 low VRAM"
- Check: faster-whisper large-v3-turbo (int8 ~1.6GB, non-streaming), moonshine (tiny/base), whisper.cpp, distil-whisper.
- Constraints that decide it: **streaming (live partials — the pipeline depends on them), realtime RTF on 3050 fp16, VRAM ≤1.5GB, EN-only fine (user is EN), accuracy ≥ parakeet.**
- Known prior verdicts (skills): CPU int8 on this i5 = RTF 5-16 (not realtime) — anything CPU-only is out. Parakeet already hits RTF 0.06-0.12 GPU fp16.
- Expected honest outcome: **keep Parakeet** (already optimal for the constraints); document the comparison table in the plan's results section. If a challenger wins on paper by a large margin, note it as a future experiment — do NOT swap engines in this plan (YAGNI).

### Task D2: VRAM budget verification with TTS off (measurement, no code)
```bash
starlight tts off
sleep 5; nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader
nvidia-smi --query-compute-apps=pid,used_memory --format=csv,noheader
curl -s http://127.0.0.1:8766/health   # parakeet resident, still fine
# Record: expected ~1.4GB used (parakeet alone), ~4.4GB free
# Then a live wake→ASR timing (once mic is unfrozen from Phase B):
# say "hi moonlight open spotify" → journal WakeDetected → first ASR partial timestamps
```
Document measured: VRAM before/after, wake→first-partial latency. Target architecture confirmed: VAD CPU (done), ASR resident-GPU (unchanged), no swap-in latency.

### Task D3: Record findings
Append to this plan: comparison table + decision + measured numbers.

---

## Execution order (user priority)
**A (toggle) → B (mic freeze — the actual "not responding" fix) → C (Pocket fallback) → D (ASR research).**
B is the root-cause fix for the wake failure; A is quick and explicitly requested first; C makes the loop useful with TTS off; D is documentation/verification. After B2's restart, immediately do the 10× "hi moonlight, open spotify" live test (carried over from this morning's plan — acceptance criteria unchanged).

## Risks / tradeoffs / open questions
- **Guardian paused while TTS off**: if GPT-SoVITS is re-enabled later, `starlight tts on` re-arms it. If the user forgets TTS is off, Pocket covers replies — by design.
- **Watchdog restarts are blunt**: a 10s freeze threshold could fire during a legitimate PortAudio hiccup; restart cost is ~10-20s (conversation JSONL persists). Fine vs 3-hour deafness. The event `MicFrozenRestart` lands in the timeline for observability.
- **Pocket voice fidelity**: Pocket qiqi/zero_two are the Persona-worker voices (26 workers, CPU, fast) — not GPT-SoVITS quality, but instant and exactly what the user asked for while the main TTS is down.
- **HUD toggle wiring**: A1 recon may reveal the GPU panel already shells out to `starlight` CLI verbs — then A3 is a one-line repoint. If instead it talks to a proxy endpoint, add a tiny `/tts/mode` handler on the engine following the existing proxy pattern.
- **Open question**: exact Pocket /say contract (C1 answers it before C2 is written — do not guess).
- **moonlight-guardian vs starlight-guardian**: two guardians exist in this ecosystem; A1 recon must confirm which timer(s) actually restart moonlight-tts (list-timers showed `moonlight-guardian.timer` active; `starlight-guardian.service` is inactive/n-a). The off sequence stops whichever the recon confirms.

## Acceptance criteria (definitive)
1. `starlight tts off` → moonlight-tts stays **inactive ≥2 min** (guardian cannot resurrect); `starlight tts on` → health 200 with voices.
2. Voice loop recovers from an induced freeze: after B, kill -STOP on the capture stream equivalent or wait for organic freeze — watchdog restarts within ≤15s; `/debug/wake` shows fresh `mic_age_s` and flowing chunks.
3. With TTS off: 10/10 "hi moonlight, open spotify" wakes (or, at minimum, wake fires and journal shows WakeDetected + ASR partials — the carried-over human test).
4. `/chat` with GPT-SoVITS off returns a reply that plays via Pocket and appears in the `:8760/jarvis` panel.
5. Idle CPU stays ≤10% (regression check on this morning's win); ASR unchanged (parakeet resident), VRAM with TTS off ~1.4GB.

## Results (measured during execution, 2026-09-01)

### Phase A — TTS kill-switch ✅
- A1 findings: Ctrl+P → GPU panel → `starlight voice gpu/tts off` → `realtime_voice.py` did a BARE `systemctl stop` (resurrected in ≤60s). THREE resurrecters found: `moonlight-guardian.timer` (60s), `starlight-gpu-manager.timer`, and **sysmon's own `try_heal_service`** (voice-loop-internal, 20s ticks) — plus a 4th hidden one: parakeet's `ExecStartPre` gates on :9880 health (blocks ASR restarts, doesn't resurrect TTS).
- `starlight tts off|on|status` implemented (switchboard `tts_power`), registered in `main.py CLI_COMMANDS`, `voice tts` repointed, sysmon mode-aware (`critical_services()` skips TTS heal when off), mode file written FIRST (race fix), parakeet drop-in `tts-off.conf` makes ExecStartPre mode-aware.
- Verified: off holds ≥100s through guardian+gpu-manager+sysmon cycles (resurrection raced twice before the fixes — all closed). GPU: 4230 → 1345 MiB (parakeet alone).

### Phase B — capture-freeze watchdog ✅
- Watchdog caught a REAL freeze during testing: `mic frozen 11s — restarting voice-loop` → loop self-healed in seconds. The 3-hour-deaf failure mode is now a ≤15s blip.
- `mic_age_s` live in `/debug/wake`; UI shows "MIC STALLED — WATCHDOG RESTARTING" (red) on staleness >10s.
- Tests: test_capture_watchdog.py 3/3.
- Bug fixed en route: my module-level `import time` collided with a function-local `import time` in read_chunk → UnboundLocalError killed the loop at first chunk — removed the shadowing local import.

### Phase C — Pocket fallback ✅
- Existing `_pocket_emergency` extended with a kill-switch fast-path (mode=off → straight to Pocket, no 3x-retry dead-wait on :9880). Tests: test_pocket_fallback.py 3/3.
- E2E verified TWICE live: `/chat` → LLM reply → Pocket spoke it (`engine: pocket_fallback`, audio played, VoiceLoopComplete in UI).

### Phase D — ASR verdict ✅
- **Keep Parakeet-Unified EN 0.6B GPU-resident fp16 (1.32GB)** — research (typilot/localaimaster/openwhispr/gladia, 2026): Parakeet Unified 5.91% WER = best EN accuracy of the small models; Whisper large-v3-turbo is 7.75% AND non-streaming; Moonshine is edge-class; Canary-Qwen 2.5B doesn't fit 6GB alongside anything; parakeet CPU-int8 exists (~650MB) but this i5 measured RTF 5-16 (not realtime). Streaming transducer + no silence-hallucination + already integrated = optimal. No change.
- VRAM budget with TTS off: **1345 MiB used / 4460 free** (parakeet alone resident). VAD on CPU (0.4ms/frame). Architecture exactly as user described: VAD-CPU always-on → ASR-GPU resident → instant transcription on wake.

### Live acceptance ✅ (11:01-11:03, GPT-SoVITS OFF the whole time)
- Double-clap → WakeDetected → 40s command captured → SpeakerVerified → ASR: "Hold my hand, please. This wind could blow me away..." (6.0s final, live pre-transcript instant) → LLM → **Pocket TTS voice reply played** → VoiceLoopComplete. Follow-up turn 9.3s round-trip.
- Post-wake speech gate recalibrated 0.04→0.02 RMS (quiet room + 56% gain made the old threshold reject distant speech as "quiet audio").
- Bonus finding fixed: mic unfrozen (the actual wake-killer this morning) — watchdog now guards it forever.

### Commits (pushed to origin main)
6dd02a1 tts kill-switch (switchboard + sysmon + CLI_COMMANDS) · e0687f0 voice tts delegates to kill-switch · 0e87adc capture-freeze watchdog · a329c22 Pocket fast-path + sysmon race fix · 6f9aa2a parakeet ExecStartPre mode-aware · 74cc886 post-wake speech gate 0.02

### Open / future
- Parakeet ASR watchdog restart-loop (chronic 8-min memory cycle, seen 04:40-09:30) — separate issue, likely needs the MemoryHigh tuning + nightly restart; NOT part of this plan but worth a dedicated session.
- GPT-SoVITS stays off by user choice; `starlight tts on` re-arms everything (verified).
- Whisper CPU models cached but unused — fine.
