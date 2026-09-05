# Plan: ASR streaming rollout — commit, regression-gates, docs, cross-train

**Date:** 2026-09-06 02:24 IST
**Status:** Phase 4d (final wrap-up) of the streaming ASR rebuild
**Repo:** ~/Projects/starlight (master; remote origin = Starlightmii/starlight-engine)

## Context — where we are

Tier A streaming is **built, tested, and running live** on parakeet-asr.service:

- `engines/asr/streaming.py` — StreamingSession (sliding-window partials,
  full-buffer final, partial-reuse). 13/13 unit tests green + GPU integration
  gate (streamed final == offline final on 12.24 s utterance).
- `engines/asr/parakeet_asr_server.py` — `ASR_STREAMING=on` (default) wires
  the session into the WS handler; `off` = byte-for-byte legacy path.
- Live after-bench (real-time pacing, fixed client):
  - 8 s utterance: end→final **0.24 s** (legacy 0.51–7.76 s; old bench 12.31 s)
  - first partial **0.8 s**, partial cadence ~1.2 s steady (legacy collapsed O(n²))
  - transcripts identical to offline; RSS flat across soak runs; VRAM +50 MiB;
    NRestarts=0; watchdog silent; VAD wake-gate verified (model resident in
    VRAM, idle GPU 0%, live_asr client streams fine, 5s partial-liveness
    guard unchanged).
- Fixed en route: bench client pacing bug (client-side, not server);
  `maybe_partial()` legacy-path `transcribing` UnboundLocalError (unit tests
  can't cover async WS paths — noted as a gap).
- Committed so far: `021d7f1` (streaming.py + tests + bench + research + baseline).
  **Uncommitted:** server patch (streaming wiring), bench fix (v2 client),
  `streaming.py` pending() addition, 3 result JSONs (baseline2/streaming/streaming2).

## Goal

Finish the rollout honestly: scoped commit, regression gates that actually
run, docs that match reality, then cross-train Starlight Sessions with provenance.

## Step-by-step

### 1. Scoped commit (server + bench + results)
- `git add engines/asr/parakeet_asr_server.py engines/asr/bench_asr.py
  engines/asr/streaming.py engines/asr/bench_results_baseline2.json
  engines/asr/bench_results_streaming.json engines/asr/bench_results_streaming2.json`
- Commit message: streaming wiring + fixed bench + honest before/after numbers.
- **Do NOT add**: `engines/voice/tui4/snapshots/*.svg` (6 files — modified by
  someone else's `ebc0d91` snapshot work, not mine; leave untouched).
- Verify with `git status` → clean except the svg files + untracked junk.

### 2. Async-path regression test (fill the unit-test gap)
- The `transcribing` UnboundLocalError slipped through because `test_streaming.py`
  only tests the pure session logic — no WS-handler coverage.
- Add `engines/asr/test_server_ws.py`: spins up `handle_websocket` over a real
  `websockets.serve` loopback with a FakeTranscriber injected via env/monkeypatch,
  streams 3 chunks + `{"type":"end"}`, asserts partial/final JSON contract
  (keys, empty-final guard <1600 bytes, partial cadence).
- Both paths: `ASR_STREAMING=on` and `off` (the off-path is the one that bit us).
- Run: same venv python, standalone `__main__` runner (no pytest in that venv).

### 3. Docs sync (RESEARCH_streaming.md + REAL-TIME-PIPELINE.md)
- RESEARCH_streaming.md: append "Deployment status" section — measured numbers
  from the fixed bench (before/after table), the bench-client pacing lesson,
  the legacy-path bug + fix, open item: unidentified 2-min-cadence keep-alive
  prober on :8765 (15 hits/30 min; source NOT found — watcher saw nothing,
  guardian/moonlight scripts cleared, core/watchdog.py L36 has the wrong-port
  URL but that unit is inactive).
- docs/REAL-TIME-PIPELINE.md: update the ASR section (Tier A, first partial
  ~0.8s, final <0.25s after silence, cadence 1.2s, ASR_STREAMING toggle).

### 4. Push + verify
- `git push origin master` (Starlightmii/starlight-engine).
- Verify: `gh api repos/Starlightmii/starlight-engine/commits/<sha>` or
  `git ls-remote origin master` shows the new SHA.

### 5. Starlight Sessions cross-training (provenance-honest)
- Session log entry for the streaming ASR rollout — token-only honest provenance:
  which files were read (nemo transcription.py L201/L505-519 for ndarray path),
  what was measured (live service probes, before/after bench), what was fixed
  (bench pacing, legacy nonlocal bug).
- Where: `~/Documents/Starlight Memories` (canonical repo per user profile) —
  check for an existing AI-log/journal convention file first, append there;
  if none matches, create `engines/asr-streaming-rollout-2026-09-06.md` note +
  commit proactively (repo commits are expected, no need to ask).

### 6. Soak check before sign-off
- `systemctl --user show parakeet-asr -p NRestarts` still 0.
- journalctl since deploy: no watchdog restarts, no WS errors, handshake-failed
  rate unchanged (pre-existing noise, not ours).
- VRAM/RSS stable vs the 02:00 snapshot (1372 MiB / ~3.5 GB RSS).

## Files likely to change

- `engines/asr/test_server_ws.py` (new)
- `engines/asr/RESEARCH_streaming.md`, `docs/REAL-TIME-PIPELINE.md` (edits)
- `~/Documents/Starlight Memories/…` (session note)
- Git: 2 commits (code; docs+memories can ride together)

## Validation gates (all must pass before "done")

1. `python3 test_streaming.py` → 13/13 (session logic)
2. `python3 test_server_ws.py` → all green incl. legacy path
3. `bench_asr.py --tag verify` vs streaming2 numbers: final <1.0 s on 8 s
   utterance, first partial <1.5 s, no text regressions vs baseline texts
4. `git status` clean (svg files excluded by not staging them, not by stashing)
5. Push verified by ls-remote SHA match
6. Soak: NRestarts=0, no new WS errors in journal

## Risks / open questions

- **Identified but unfixed**: the :8765 keep-alive prober (15/30 min ≈ 1/2 min
  cadence) — cosmetic log noise, trace-printing next time it fires would
  identify it (needs `websockets` debug logging or an OS-level trace; low
  priority, zero functional impact).
- **Snapshot svgs**: modified by another workstream (ebc0d91 authored before
  my session) — do not touch, do not commit.
- `pending()` added to streaming.py post-commit — the new WS test covers it
  indirectly; consider folding test additions into the same commit.
- GPU WS test needs the model loaded (~100 s) or a FakeTranscriber path —
  plan for FakeTranscriber (fast, hermetic); GPU integration gate already
  passed and doesn't need re-running.

## Out of scope (deferred)

- Tier B true cache-aware streaming (`encoder.cache_aware_stream_step`) — only
  if the after-bench targets ever miss.
- The 513-hits/7d historical handshake noise cleanup (T10) — needs source
  identification first.
- tui4 snapshot svgs — different workstream.
