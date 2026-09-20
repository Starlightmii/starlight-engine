# Phase C — Realtime Latency Research (2026-09-21, Mochi)

Question: how do we make the voice loop feel continuous (no perceived turn delay)
on a 6GB GPU shared by ASR+LLM+TTS — without stack rewrites.

## What the stack ALREADY does right (verified in code)

| Stage | Mechanism | Ref |
|---|---|---|
| LLM→TTS overlap | LLM streams; each complete sentence is sent to TTS in its own thread immediately | voice_loop.py:2096-2168 |
| Sentence split | LLM stream buffered; regex sentence split; emoji stripped | voice_loop.py:1201-1212, 2124-2137 |
| Barge-in | turn_id abort + /stop + pre-roll deque (~3s) + fresh cmd buffer | voice_loop.py:2113-2123, main.py:838-868 |
| Echo guard | spoken-sentence registry + token/similarity echo check | voice_loop.py:77-111 |
| TTS VRAM governor | MAX_LOADED_VOICES=2, LRU eviction, free-mem target, keep-warm pauses while busy | engines/tts/server.py:80-179 |
| ASR resident | loaded ONCE at boot (fp16, ~0.76-1.9GB), never auto-unloads | parakeet_asr_server.py:56-85, 352-353 |
| Endpointing | FireRed gate + semantic VAD + 3-chunk anti-echo streak | main.py:397-407 |

STALE GAP: the 2026-09-19 gap-plan item "gpu_juggler unloads ASR each turn" is
DEAD CODE — `juggler_asr_sleep/wake` (voice_loop.py:630-656) and gpu_juggler.py
have zero callers. ASR is already resident. Remove the item from the gap plan.

## RANKED RECOMMENDATIONS (latency win ÷ risk)

| # | File | Change | Est. win | Risk |
|---|------|--------|----------|------|
| 1 | voice_loop.py (~2127) | First-chunk clause flush: if buffer has no sentence-ending punct but exceeds ~60 chars and hits `,;:—` + word-count ≥ 8, flush as first TTS chunk. Production stacks (Pipecat/LiveKit) all start audio on clause, not sentence. | 300-800ms TTFA on long first sentences | LOW — additive, only first chunk |
| 2 | tts/server.py + voice_loop.py | Enable `streaming_mode=2` (GPT-SoVITS standard streaming: overlap_length=2, min_chunk_length=16) as the new default — the 2026-09-12 double-free was per-request ALTERNATION, already fixed by synced global. Soak-test 24h before default. | 150-300ms per sentence | MEDIUM — soak test; revert = flip F5 switch |
| 3 | tts/server.py `_ensure_headroom` | Governor is LLM-blind: with model switch→local, MiniCPM (~0.8-1.5GB) lives in VRAM but `target_free_mb=1500` doesn't count it → voice load can OOM or thrash. Add :8081 presence check (+ its ~1.5GB) to target_free_mb when llm_mode==local. | prevents 30s reload stalls; protects realtime mode | LOW-MED |
| 4 | voice_loop.py | `both` LLM mode as default when wake switch = listen-all (realtime expectation): local 0.8B first (~100ms TTFT), cloud on fallback. User can still pin omni via TUI row. | ~900ms avg turn latency | LOW — both-mode exists (realtime_voice.get_mode) |
| 5 | voice_loop.py:571-656, gpu_juggler.py | Delete dead juggler code (never imported) or wire it; removing removes confusion, no runtime change. | 0ms (hygiene) | LOW |
| 6 | main.py _on_command_ready | Parallelize speaker-verify with LLM prefill: start verify thread and LLM prefetch simultaneously, drop verify result in before TTS (verify capped 1-2s on 8s head already). | 300-1000ms when verify is slow | MEDIUM — ordering touch |

## Not recommended
- vLLM/whisper-class re-serves (memory says: VRAM doesn't fit, stack works)
- Full-duplex rewrites à la Moshi/Pipecat — the existing pipeline already
  implements the same patterns (per-sentence threads, pre-roll, barge-in).
- CPU ASR for realtime (measured 0.4x RT; zipformer CPU is the only fallback).

## Sources
- Pipecat docs — pipeline/streaming architecture, 500-800ms conversational target
- dosmoon.com Parakeet-on-consumer-GPU (VRAM behavior on long audio; chunking)
- GPT-SoVITS streaming modes doc (mode 2: overlap_length, min_chunk_length)
- Deepgram voice-agent docs (echo/barge-in patterns — parity with ours)
- Local code audit: voice_loop.py, tts/server.py, gpu_juggler.py, parakeet_asr_server.py
