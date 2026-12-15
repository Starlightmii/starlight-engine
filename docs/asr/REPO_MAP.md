# ASR Stage 0 — REPO_MAP

Read-only repo mapping for the ASR service handoff prompt (2026-10-16).
Repo root `/home/starlight/Projects/starlight`. All paths absolute. Nothing was
edited in this pass; the only writes are this file and the two bench artifacts
listed in §11. **Ground-truth fixtures do not exist yet — see §12.**

---

## 1. ASR model load

| What | Where |
|---|---|
| Model path constant | `engines/asr/parakeet_asr_server.py:37` → `/opt/starlight-venvs/models/parakeet-unified-en-0.6b/parakeet-unified-en-0.6b.nemo` |
| Load function | `parakeet_asr_server.py:56` `load_model()`; `ASRModel.restore_from(MODEL_PATH, map_location="cpu")` at `:68-71` |
| `validation_ds` patch (NeMo 3.1 transcribe crash workaround) | `:75-77` |
| Device / dtype | `:80-81` `cuda` → `float16`, else `cpu`→`float32`; cast at `:95` `.to(device=device, dtype=dtype).eval()` |
| VRAM gate | `:85-94` `ASR_MIN_FREE_MIB` (default 1700), `ASR_VRAM_WAIT_S` (default 600), polls `torch.cuda.mem_get_info()[0]` |
| Load once | `MODEL` global `:45`, guarded by `MODEL_LOCK` `:46`/`:59`; never auto-unloads |
| `torch.inference_mode()` | **NOT FOUND** — inference runs without it (add in P0-2) |
| `torch.set_default_dtype` call | **NOT FOUND** (good) |
| `PYTORCH_CUDA_ALLOC_CONF` | **NOT SET in code**; set for the process by the systemd unit (`Environment=PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`, unit line 13) — already satisfied |

## 2. Streaming loop — sliding-window re-decode, NOT stateful chunked RNN-T

- `engines/asr/streaming.py:22` `class StreamingSession` — contract docstring `:9-13`.
- Defaults `:23-24`: `window_s=10.0`, `min_partial_s=0.5`, `cadence_s=1.2`.
- Partial = **full `model.transcribe()` over the tail window** `:53-70`, window at `:72-75`.
  → **partials are NOT append-only**: each partial is an independent decode of
  `buf[-10s:]`; text can change/shrink between emits. (Report F12/P1-5 case confirmed.)
- Final = full-buffer decode with a reuse fast-path `:78-90`.
- Transcriber adapter (ndarray input path, no temp WAV/Lhotse) `:111-125` (`make_nemo_transcriber`).
- Server wiring: `parakeet_asr_server.py:249` `handle_websocket`; session built `:258-264`
  (same 10.0/0.5/1.2 values); non-blocking partial dispatch `:266-284`; called from
  binary frames (`:331-333`, ≥0.2 s since last check) and the 0.5 s recv timeout `:322-324`;
  `{"type":"end"}` → `maybe_partial()` then `session.finish()` `:337-345`.
- Legacy path (`ASR_STREAMING=off`) still present `:151-171` + `:295-317`; default is
  streaming **on** (`:41 const`, no `Environment=ASR_STREAMING` in the unit, so code default applies).

## 3. Left/chunk/right context config

- **NOT FOUND in code or units** — the service never sets
  `left_context_secs / chunk_secs / right_context_secs / att_context_size_as_chunk`.
- The shipped model config proves it decodes in **offline/full-context mode**:
  `.nemo` `model_config.yaml`: `att_context_size: [-1, -1]`,
  `att_context_style: chunked_limited_with_rc`, `decoding.strategy: greedy_batch`,
  `decoding.greedy: {max_symbols: 10, use_cuda_graph_decoder: false}`.
- Consequence: the report's preset sweep (0.56 s / 0.32 s) is **new work**, not a
  config change — it requires the chunked/stateful streaming path.

## 4. Final transcript path

- `streaming.py:78-90` `finish()`:
  - reuse last partial iff nothing new arrived AND that partial covered the full buffer
    (`_last_partial_covered_full`, `:64-66`, `:85-88`);
  - else full-buffer `transcribe()` (offline decode of the whole utterance).
- Server side `parakeet_asr_server.py:342` computes it in the executor; `<50 ms` guard → `""` `:83-84`.
- There is **no flush of a stateful streaming hypothesis** (none exists) and no incremental
  token state; "finalizer A/B" in P1-3 is therefore: keep full-buffer offline (current) vs
  the new chunked-flush path once C/P0 builds it.

## 5. VAD

Production: **FireRedVAD `VADGateFireRed`**, in-process in the voice loop (CPU, omnivad).
- `engines/voice/vad_gate_firered.py:171` class; params `:184-196`:
  `speech_on=0.50` (omnivad `threshold`), `speech_off=0.20` (interface parity; close is driven
  by `min_silence_frame`), `warmup_frames=6` (~60 ms), `min_silence_frame=20` (**≈200 ms gate close**),
  `_init_fireredvad` `:254-277`, `process_chunk()` `:279+` (accepts float32 mono 16 kHz, any length;
  docstring recommends 160-sample/10 ms chunks for 1:1 behaviour).
- Wired in `engines/voice/wakeword.py:206-214` (`vad_gate.process_chunk` + telemetry), import
  `engines/voice/main.py:34`. Silero gate retired 2026-09-19 (`scripts/apply_firered_vad.sh`);
  post-wake Silero engine retained by design (`engines/voice/vad_engine.py:27`).
- Endpointing: **client-owned** — voice loop calls `LiveASRStream.finish()` on silence
  (`engines/voice/live_asr.py:91-116`), which sends `{"type":"end"}` `:175`.
- Pre-roll: `engines/voice/main.py:295` deque sized as `3.0*16000/(16000*16/1000)` = 187 chunks
  — at the configured 80 ms chunk (`main.py:55-59`) this is ~15 s, not 3 s (latent inconsistency).
  The standalone daemon's 500 ms ring (`vad_gate_firered.py:484-485`) is **not** in the
  production path (`VADGateDaemon` `:433`, no systemd unit).
- Other VADs: `webrtcvad` NOT FOUND; legacy Silero gate file removed.

## 6. Audio capture

- `engines/voice/mic_capture.py` (sounddevice/PortAudio → PipeWire): default device, mono,
  resample to **16 kHz int16 on CPU** (numpy linear), `MIC_PREF_PATH` `:22`,
  capture-gain punch `:25`. Default `chunk_ms=16` (`:105`).
- Voice-loop runtime: `engines/voice/main.py:55-59` `target_rate: 16000`, `chunk_ms: 80` (1280 samples).
- No GPU involvement in capture/resample. `capture-hub.service` (:8768) and `wakeword.service`
  (:8767) are stale/disabled with missing scripts — not in production.

## 7. Endpoints, ports, client, systemd, VRAM gate

| Item | Where |
|---|---|
| WS | `ws://127.0.0.1:8765/ws` — `parakeet_asr_server.py:53` `WS_PORT`, serve `:381-384` |
| HTTP admin | `127.0.0.1:8766` — `:52` `HTTP_PORT`, `AdminHandler.do_GET` `:187-205` (`/health` `:189`, `/config`, `/admin/load|unload|abort`) and `do_POST` `:207-221` (F5 streaming toggle) |
| Production client | `engines/voice/live_asr.py:28` `ASR_WS_URL`; `LiveASRStream` `:35`; `send_chunk` `:82`; `finish` `:91`; recv loop `:186-210` (`{"partial"}`/`{"final"}`) |
| Batch client | `engines/voice/voice_loop.py:31-32` (`ASR_WS_URL`, `ASR_ADMIN`), `transcribe_audio()` `:662`, used `:1789`; admin load/unload `:635/:649` |
| Dead client | `engines/asr/client.py` — no callers, broken imports (missing `websockets`,`json`) |
| systemd (installed) | `~/.config/systemd/user/parakeet-asr.service`, byte-identical to repo `services/parakeet-asr.service`; `Restart=on-failure`, `RestartSec=10`, `MemoryHigh=10G/Max=12G`, ExecStartPre TTS-health gate overridden mode-aware by `parakeet-asr.service.d/tts-off.conf` |
| CPU variant | `parakeet-cpu.service` + `engines/asr/parakeet_asr_server_cpu.py`; `Conflicts=parakeet-asr.service` |
| On-demand start | `engines/voice/realtime_voice.py:779-783` toggles `systemctl --user start/stop parakeet-asr` |
| `ASR_MIN_FREE_MIB` | read only at `parakeet_asr_server.py:85` (see §1). Also budgeted as `ASR_MB=1400` in `engines/voice/vram_budget.py:34`, health `:53` |
| Watchdog | `engines/voice/asr_watchdog.py:27-30` (health :8766, restarts unit, CPU alt); `core/watchdog.py:29,36`; `cli/switchboard.py:72,78` |
| Nightly restart | `~/.config/systemd/user/starlight-asr-nightly-restart.timer` 04:00 (swap-bloat mitigation) |
| Ports currently spoken for | 8760 voice-loop, 8765/8766 ASR, 8771 engine, 9880 TTS, 9881 pocket persona, 9890 pocket-tts, 20128 router, 3800 frontend, 5199/5174 HUD, 4300 dashboard. `:8081` (llama-server LLM) and `:9885` are **free right now** (LLM off) |
| Stale launcher | `engines/asr/run_gpu.sh` points at the old USB venv (`/run/media/.../.venv`) — not used by systemd |

## 8. Warmup / canary / health / latency / tests / bench

- ASR **warmup: NOT FOUND** (`main.py` `_warmup` ~`:2340-2373` is LLM/TTS only). Canary: **NOT FOUND**.
- Health: `/health` `:189-190` (`status/state/model/uptime`); consumption by watchdog/budget/TUIs
  (they hit :8766; raw :8765 probes cause websockets handshake errors `:368-375`).
- Latency logging: server prints `[WS] Partial/Final` only; `LiveASRStream.stats()`
  (`live_asr.py:126-141`, first_partial_ms, finish_latency_ms); pipeline `[TIMELINE]` in
  `engines/voice/voice_loop.py:1665-1682` + `asr_start/done` `:1774/:1794`;
  `engines/voice/latency_report.py`.
- Tests: `engines/asr/test_streaming.py` (224 L), `engines/asr/test_server_ws.py` (152 L,
  FakeTranscriber WS contract), `engines/voice/test_vad_gate_firered.py`, wake/clap gated tests.
- Bench tool: `engines/asr/bench_asr.py` (real-time paced WS feed; writes
  `bench_results_<tag>.json`). Fixtures directory: `/home/starlight/tmp/asrbench/`
  (`spoken_2.wav`, `spoken_4.wav`, `spoken_8.wav`, `ref_full.wav` 12.2 s) — **no .txt transcripts**.
  Prior results: `bench_results_baseline{,_2}.json`, `_streaming{,_2}.json`.

## 9. Installed versions — venv `/opt/starlight-venvs/parakeet-asr` (py3.11.15)

| Package | Version |
|---|---|
| python | 3.11.15 |
| torch | 2.12.1+cu130 (cudnn 92000) |
| nemo_toolkit | **3.1.0+0f378e9d8** (source install, exact sha in version string; `nemo.__version__` not set) |
| transformers | 4.51.3 |
| lhotse | 1.33.0 |
| cuda-python legacy dist | **not installed**; modern split present: `cuda-bindings 13.3.1` (`import cuda` works) |
| triton | 3.7.1 (needed by boosting default `use_triton=True`) |
| fastapi / uvicorn | 0.137.2 / 0.49.0 (available for the new service; **ask before any install anyway**) |
| websockets / soundfile / numpy | 16.1 / 0.14.0 / 2.4.6 |
| driver / CUDA UMD | 615.71.09 / CUDA 13.4 |

## 10. Installed NeMo checks (Stage 0 #10)

- **Decoding defaults** (`nemo/collections/asr/parts/submodules/rnnt_greedy_decoding.py:615-616`):
  `loop_labels: bool = True`, `use_cuda_graph_decoder: bool = True`.
  **But the model's own config overrides the decoder CUDA graphs OFF**
  (`decoding.greedy.use_cuda_graph_decoder: false` in the `.nemo`) → report F6's
  "probably already on" is **false as shipped**; this is a one-line config experiment.
- **Boosting**: `BoostingTreeModelConfig` exists
  (`nemo/collections/asr/parts/context_biasing/boosting_graph_batched.py:43`).
  Fields: `key_phrases_file:46`, `key_phrases_list:48`, **`key_phrase_items_list:56`
  (per-stream, `PhraseItem` :37-42)**, `context_score:57`, `depth_scaling:60`,
  `use_triton:71`. Decoding config exposes `boosting_tree` + `boosting_tree_alpha`
  (`rnnt_greedy_decoding.py:2477-2478`). `per_stream_biasing_enabled` is present
  (`:803`, `:2972`) → **PR #15125 per-session boosting appears included**; confirm
  against the exact sha at implementation time.
- **`decoding_computer`**: no `def decoding_computer` in the installed package; it exists as an
  attribute of the inference pipelines (`nemo/collections/asr/inference/pipelines/cache_aware_rnnt_pipeline.py:314-317`,
  `buffered_rnnt_pipeline.py:176-179`). The example streaming script is not shipped in the wheel —
  the tuple-arity drift (NeMo issue #15795) must be settled against this exact install when the
  chunked path is written (cache-aware pipeline is the packaged equivalent).
- `PYTORCH_CUDA_ALLOC_CONF` for ASR: set only in the unit (§1) — already `expandable_segments:True`.
- Model consumers: RNNT + CTC/aux heads; `warprnnt_numba` loss loaded at restore (from service log).

## 11. Stage 0 baseline (measured 2026-10-16, current system, no changes)

Environment at measurement: GPU idle (LLM and TTS **off**), service started for the run:
`systemctl --user start parakeet-asr` (ExecStartPre TTS-wait → 180 s), model ready in
**73.2 s cold** (`cuda/float16`), **12.1 s warm** (second process, page cache hot).

a) Real-time paced WS feed (`bench_asr.py`, artifact `engines/asr/bench_results_stage0.json`):

| Fixture | audio | first partial | post-speech final (`end_to_final_s`) | wall after audio | partials |
|---|---|---|---|---|---|
| spoken_2.wav | 2.05 s | **2.240 s** (first call after load, cold) | 0.544 s | 0.70 s | 2 |
| spoken_4.wav | 4.03 s | 1.001 s | 0.477 s | 0.65 s | 3 |
| spoken_8.wav | 8.00 s | 1.002 s | 0.423 s | 0.43 s | 6 |
| spoken_20.wav (concat, /tmp) | 20.03 s | 1.002 s | 0.513 s | 0.69 s | 17 |
| spoken_pankaj_20.wav (user voice, first 20 s of `Documents/pankaj-voice.m4a`) | 20.00 s | 1.002 s | 0.260 s | 0.27 s | 15 |

(`first_partial_s` is measured from before connect, so it includes WS connect ~0.3-0.4 s.
Artifacts: `bench_results_stage0_20s.json`, `bench_results_stage0_pankaj20s.json`.
The pankaj clip is the first real user-voice fixture; WAV at
`/home/starlight/tmp/asrbench/spoken_pankaj_20.wav`, model transcript at
`/home/starlight/tmp/asrbench/spoken_pankaj_20.txt` — **unverified, needs user correction
before it can be a WER ground truth**.)

b) Steady-state per-call compute, offline decode of the sliding-window sizes (same venv/model,
`transcribe()` ndarray path, fp16, warm, median of 3 — script in `/tmp/opencode/asr_stage0_compute.py`):

| audio window | compute | implied compute-RTF |
|---|---|---|
| 0.5 s | 35.4 ms | 0.071 |
| 1.2 s | 37.5 ms | 0.031 |
| 2.05 s | 41.3 ms | 0.020 |
| 4.03 s | 58.2 ms | 0.014 |
| 8.0 s | 75.4 ms | 0.009 |
| 10.0 s | 85.3 ms | 0.009 |

c) VRAM: service per-process **1322 MiB idle → 1370 MiB after bench** (`nvidia-smi`);
separate process `torch.max_memory_allocated 1239 MiB / reserved 1250 MiB`.
Whole-GPU free after run: ~4.7 GB. Legacy figure 1542 MiB (report) ~= this measurement.

**Key Stage 0 deltas vs the report's assumptions**
1. Current system is **not** buffered streaming at all: it's offline full-context decode of a
   ≤10 s window every 1.2 s (and of the whole utterance at final). `left/chunk/right` and the
   F1/F2 presets apply only to the new chunked path.
2. Per-chunk compute is **tiny** (85 ms on a 10 s window, compute-RTF ≤0.01) — H2's
   "streaming fell behind real time" is not what the measurements show on this machine.
   The observed 1.0 s first partial is connect + 0.5 s min-audio + cadence gate, and 2.2 s
   on the very first call is cold-kernel cost (H1), not left-context buffering.
3. Post-speech final is **0.42-0.54 s**, not the 5.4 s seen in the earlier (formula-different)
   cross-check; the full-buffer offline decode itself is ~85 ms at 10 s. Re-measure the old
   5.4 s path before optimizing it (P1-3).
4. `use_cuda_graph_decoder: false` in the shipped model config (F6 assumption inverted).
5. Per-stream boosting support and triton are present in the installed NeMo; legacy
   `cuda-python` dist name is absent but `cuda-bindings` 13.3.1 provides `import cuda`.

## 12. Missing inputs (per handoff §G)

- **No ground-truth fixtures**: `/home/starlight/tmp/asrbench/*.wav` have no verified `.txt`
  transcripts (finals across runs consistently read the "quick brown fox" sentences, but that is
  model output, not ground truth). One real user-voice clip now exists
  (`spoken_pankaj_20.wav`, §11) with a model transcript awaiting user correction. The 10 WAVs
  with exact transcripts (5 vocab, 3 plain commands, 1 with a 600 ms pause, 1 whispered +
  3 false-positive sentences) still must be recorded/generated.
  **Blocking for P1-3/P1-4/P2-2 acceptance numbers, not for P0.**
- The "20 s Nemotron comparison recording" from the brief was provided by the user as
  `~/Documents/pankaj-voice.m4a`; its first 20 s are converted and measured in §11.
- Artifacts created by this Stage 0 run: `docs/asr/REPO_MAP.md` (this file),
  `engines/asr/bench_results_stage0.json`, `engines/asr/bench_results_stage0_20s.json`
  (+ service started and left running; LLM/TTS untouched).
