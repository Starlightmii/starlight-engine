# Adaptive GPU admission (optional TTS work)

Live baseline on RTX 3050 6 GiB: 1716 MiB LFM3 + 1384 MiB Parakeet +
1026 MiB GSV-Lite; reported device free 951 MiB. Do not apply MiniCPM5
KV-cost estimates to LFM3. Preserve selected model, KV types, context,
voice, required ASR, and required TTS synthesis.

The voice resource monitor takes one device sample and one GSV health sample
each cycle; all speculative decision paths and voice-count reads are cache
only. The dashboard's existing GPU fields use this sampled data. Optional
headroom is the minimum of the device's reported free memory and CUDA free
memory. Multiple GPU rows, unknown or stale telemetry defer optional work.
Two successive samples >=1280 MiB clear pressure; <1024 MiB immediately
asserts it. A cold optional load additionally needs two samples >=1920 MiB.
These conservative thresholds are initial policy choices, not calibrated
allocation guarantees.

Warm canonical aliases are no-ops. Wake, persona select and typed-chat
pre-turn hooks only observe cached state. A cold speculative preload is
eligible only after a valid speech-turn reservation, with one worker and one
attempt per turn. The new TTS server advertises its capability and rechecks
current turn, playback, synthesis lock and live CUDA headroom. No retries
for optional loads; a native load already underway cannot safely be revoked.
A completed/failed load invalidates old client telemetry. The required /say
path and explicit /preload remain unchanged. A cold voice under pressure
loads when required by verified speech, rather than racing ASR/LLM earlier.
Speculative prepared speech also requires headroom; it remains experimental.

No automatic context changes, model unloads, GPU clock changes, service
restarts by the new policy, or UI changes. The legacy bundled MiniCPM
governor remains separate and only runs with known TTS telemetry. This
reduces speculative contention, not a guarantee against required-work OOM.
Full kernel-level scheduling and calibration of real voice-swap peaks are
outside this patch.
