# Audio echo / reverb audit — both voices (2026-12-25)

## Symptom
Echo / reverb-like doubling heard on both GSV-Lite 0.4.8 and native ggml v7.2
during the A/B speaker playback.

## Root cause (confirmed)
**My playback wrapper sent every test WAV to TWO sinks at the same time:**
`alsa_output.pci-0000_00_1f.3.analog-stereo` (built-in speakers) and
`bluez_output.98_47_44_4A_C6_B4.1` (Bluetooth). Bluetooth adds ~100–250 ms of
buffer/codec latency, so the same phrase arrived twice with a delay — perceived
as echo/reverb/comb filtering on **both** engines equally, since the playback
layer was shared. Both `paplay` calls returned 0, so it looked clean in logs.

**Fix:** play to ONE sink only. Since the Bluetooth device has since disconnected,
`pactl list short sinks` now shows only the analog sink; the single-sink replay
of `live-say2.wav` completed cleanly (exit 0).

## Everything else audited (no echo found)
| Check | Result |
|---|---|
| ggml long WAV autocorrelation (40–400 ms lags) | no peaks >0.35 (only 22–27 ms pitch periodicity) |
| GSV-Lite long WAV autocorrelation | no peaks >0.35 |
| ggml no-GRU long WAV | only 22–27 ms pitch periodicity |
| QiQi `ref.wav` (reference recording) | no echo peaks |
| ggml `/synthesize_stream` PCM autocorrelation | no echo peaks; 8.42 s vs 8.04 s non-stream |
| Clipping (both voices) | 0 samples; peaks 0.502 / 0.705 |
| Trailing silence | ggml 0.244 s, GSV 0.309 s (silence, not echo) |
| PipeWire loopback / remap / combine modules | none |
| Default source / monitor feedback | default = analog mic (not monitor); AEC sink absent; sources suspended |
| Leftover `paplay` / playback processes | none |
| GSV-Lite `overlap_samples` patch | speed-scaled overlap in `infer_stream`; `/synthesize` uses non-streaming `infer` |
| ggml SOLA 320-sample overlap-add | crossfade in streaming path only; autocorrelation clean |

## Residual / secondary risks worth knowing
1. **Model-inherent timbre:** QiQi's voice comes from the same checkpoint in both
   engines; any room character baked into the training/reference voice will be
   present in both — that is voice character, not a delay echo.
2. **Theoretical SOLA mismatch:** `sola_stitch` crossfades at `best_off` while the
   next tail is sliced at a fixed `overlap_samples`; if they diverge, streaming
   could produce a subtle metallic/phase artifact at chunk boundaries. Not
   observed in the autocorrelation test above, but worth noting for `/synthesize_stream`.
3. **Two active output devices:** if both analog and Bluetooth speakers are
   connected again, never play the same stream to both; use `paplay -d <one-sink>`.
4. **Bluetooth speakerphone mode:** some BT devices route mic → speaker and add
   their own echo; if the remaining echo is on the BT speaker, switch it out of
   hands-free/profile mode or use analog only.

## Current state
`starlight-ggml-tts.service` active on `:9880`, GSV-Lite stopped, GPU 453 MiB,
only the analog sink present. Single-sink playback is now the rule.
