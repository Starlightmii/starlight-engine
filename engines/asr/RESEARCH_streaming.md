# Parakeet ASR streaming research (Phase 1) — 2026-09-05

Provenance: all API facts below were read directly from the installed sources
(venv `/run/media/starlight/Data Storage/MOONLIGHT V2/.venv`, NeMo 3.1.0+0f378e9d8,
torch 2.12.1+cu130). Researched in-session per plan fallback (subagents have a 7/7
death record on this OmniRouter). No facts from memory.

## Installed streaming API surface (`nemo/collections/asr/parts/utils/streaming_utils.py`)

- `CacheAwareStreamingAudioBuffer` (L1557): **a simulator, not a live-mic API.**
  You load full audio upfront (`set_signal`), it iterates pre-cut chunks.
  Requires `model.encoder` to subclass `StreamingEncoder`; calls
  `encoder.setup_streaming_params()` if `streaming_cfg` missing; splits by
  `streaming_cfg.chunk_size` / `shift_size` (list-aware: first chunk vs rest).
- `FrameBatchASR` (L736) + `FeatureFrameBufferer` (L611): classic
  overlapping-window streaming (defaults frame_len=1.6s, total_buffer=4.0s).
  `transcribe(tokens_per_chunk, delay)` → greedy-merged text per window.
  Assumes an RNNT decoder/joint (`blank_id` from decoder/joint vocabulary).
  Runs the model once per overlapping window — windowed offline, NOT cache-aware.
- `BatchedFrameASRRNNT` (L1024): same, batch dim = independent audio streams.
  `FrameBatchASRTDT` / `BatchedFrameASRTDT`: TDT-head variants.
- True cache-aware step: `parts/mixins/streaming.py` L40
  `StreamingEncoder.cache_aware_stream_step(processed_signal,
  processed_signal_length, cache_last_channel, cache_last_time,
  cache_last_channel_len, keep_all_outputs, drop_extra_pre_encoded,
  bypass_pre_encode)` — per-chunk encoder forward with carry-along cache
  tensors. This is what the buffer simulator drives under the hood.

## Model + server facts (verified)

- parakeet-unified-en-0.6b: hybrid RNNT+CTC BPE transducer, cache-aware
  Conformer encoder, offline WER 5.91% (EN); streaming-capable per model card.
- Server load path: `ASRModel.restore_from(path, map_location="cpu")` →
  `.to(cuda, fp16)`, patches missing `cfg.validation_ds` (NeMo 3.1 transcribe()
  reads `validation_ds.use_start_end_token` → NoneType crash).
- Per-call cost today: temp WAV write + `MODEL.transcribe([path])` → NeMo
  constructs a fresh Lhotse dataloader per call (journal spam confirms: Lhotse
  "configuration keys are ignored" warnings fire per transcribe).
- Measured fixed overhead ≈ **1.2 s/call** (2s utterance: 1.4s final latency
  where GPU math at RTF≈0.05 is ~0.1–0.2s).

## Latency budget (baseline probes 2026-09-05 22:15, live service)

| utterance | wall total | partials | final latency (wall − audio) |
|---|---|---|---|
| 2 s | 3.44 s | 0 | ≈1.4 s |
| 4 s | 6.82 s | 1 @ 0.71 s | ≈2.8 s |
| 8 s | 16.28 s | 1 @ 0.71 s | ≈8.3 s |

Interpretation: cost per transcribe ≈ fixed overhead (~1.2s) + buffer_len ×
RTF. Full-buffer partials fired every ≥1.2s accumulate O(n²) wall time, and the
`transcribing` gate serializes calls so partial cadence collapses as the buffer
grows (only 1 partial fired on the 8s utterance).

## Decision (T2 gate)

**Chosen: Tier A — sliding-window partials + full-buffer final (+ final-reuse
when the tail is unchanged since the last partial).**

- Partial path: transcribe only the **last 10 s window** → per-call cost
  constant (~1.2–1.5s) → cadence stable ~1/1.2s, O(n²) gone.
- Final path: transcribe the **FULL buffer once**. Correctness for long
  utterances — consumers rely on complete text (3-min YouTube monologue is a
  real case, per asr_watchdoc docstring). Full-buffer final at RTF≈0.05 is
  cheap; it was the repeated calls that were expensive, not the length.
- Final-reuse: cache the last partial's (window_bytes → text); if the full
  tail is unchanged when `{"type":"end"}` arrives (user went silent), reuse
  the transcript without a GPU call.
- Contract unchanged: JSON keys, admin endpoints, empty-final guard
  (<1600 bytes), even-length trim, `ASR_STREAMING=off` byte-for-byte fallback
  to today's code.

Escalation (only if the after-bench misses targets): Tier B — true cache-aware
streaming via `encoder.cache_aware_stream_step` + manual greedy RNNT decode
(~150 lines of new decoder risk on a hybrid head). Deferred.

Why not the `FrameBatchASR` family: overlapping-window re-transcription costs
the same O(window) per call as Tier A with more integration risk; its defaults
are tuned for classic RNNT, and parakeet-unified's hybrid head is not its
target.

## Targets (T8, evidence-adjusted)

R3 provisional targets assumed sub-500ms partial cadence — unreachable with
1.2s fixed per-call overhead. Cadence stays ≥1/1.2s = today's contract, so
consumers see no regression. Hard gates (unchanged from plan):

- 8s: final_latency < 2.0s (from 8.3), rtf_final < 0.25 (from ~1.0)
- 2s: final_latency < 1.6s (from 1.4 — must not regress)
- first partial < 1.5s; stable partial cadence during continuous speech
- VRAM growth < 300MB, RSS flat, 12h soak with 0 watchdog restarts

Reference: Gemini Live voice ~1–2s response (engines/voice/benchmark.py
header). NeMo chunked-infer RTF figures are model-class-specific, not a public
bar — the plan's gates are the acceptance criteria.

## Open verifications during implementation

- `MODEL.transcribe()` may accept `np.ndarray` input (would kill the temp-WAV
  write). Verify once on the live instance; keep the WAV path if not.
- GPU integration test: streaming final text must equal offline
  `transcribe()` text on `ref_full.wav` (WER sanity gate).

## Deployment status (2026-09-06, commit 60d0b9a)

**Live on parakeet-asr.service, ASR_STREAMING=on default.** Both open
verifications above resolved: ndarray input accepted (temp-WAV write gone;
NeMo `transcription.py` L201/L505-519 path), GPU integration gate green
(streamed final == offline final on 12.24s utterance, `test_streaming.py`
13/13 + GPU gate).

Measured (fixed bench client, real-time pacing; `bench_results_baseline2.json`
vs `bench_results_streaming2.json`, same server binary):

| metric | legacy | streaming |
|---|---|---|
| 8s utt end→final | 0.51–7.76s (varies w/ partial backlog) | **0.24s** |
| 2s utt end→final | 1.17s | 0.19s |
| first partial | 1.0–2.5s | **0.8s** |
| partial cadence | erratic (0.6–6.8s gaps, O(n²) collapse) | ~1.2s steady |
| transcripts | identical | identical |
| RSS / VRAM | — | flat soak; +50MiB; NRestarts=0 |

All hard gates met (final_latency 0.24s < 2.0s, rtf < 0.25, first partial
0.8s < 1.5s, no 2s-utt regression, VRAM/RSS/soak green).

### Lessons (bench + legacy-path bugs found during rollout)

1. **Bench client pacing**: original client fed audio at ~1.5× real time
   (sleep(0.2) + 0.05s poll per 0.2s chunk) — wall-minus-duration measured
   the *client*, not the server; a 12.31s "final latency" was pacing artifact.
   v2 paces chunks at exact t0+0.2i capture timestamps and measures
   end→final separately. Trust no latency number from a client that isn't
   itself paced at 1.0×.
2. **Legacy-path UnboundLocalError**: wiring streaming in dropped
   `transcribing` from `maybe_partial()`'s `nonlocal` — legacy mode crashed
   on first partial. Unit tests only covered the session class, not the
   WS handler; `test_server_ws.py` (9/9, both modes, FakeModel — no GPU
   load) now guards exactly this. `ASR_STREAMING=off` flip during baseline
   capture is what caught it — flip every feature flag you add, on the
   live service, before calling it done.
3. **Keep-alive prober on :8765 (OPEN)**: ~1 hit / 2 min of
   `InvalidUpgrade: Connection: keep-alive` (15/30min observed; 513/7d
   historical). Source unidentified — 5s `ss` polling missed it, guardian
   and moonlight scripts cleared, `core/watchdog.py` L36 has the wrong-port
   health URL (:8765 instead of :8766) but that unit is inactive. Cosmetic
   log noise only; zero functional impact. Next step if it bothers:
   `websockets` trace logging or `tcpdump -i lo port 8765` for one cycle.

