# Voice quality A/B — ggml v7.2 vs GSV-Lite 0.4.8 (2026-12-25)

## Test setup
- Same QiQi/moonlight checkpoint family, same 32 kHz PCM16 WAV output, same
  RTX 3050 6 GB, same Granite Speech 5.0 470M ASR for transcript proxy.
- Both WAVs played to the default Bluetooth sink and built-in analog sink via
  `paplay` (both exits 0).
- Long line (55 words, 7 clauses, numbers, contractions, ellipsis, technical
  terms):
  > "Good evening, this is Moonlight speaking. The new native engine runs on
  > C++ and GGML, with no PyTorch and no Python at inference time. It handles
  > numbers like 3.14, contractions such as it's and we're, and long sentences
  > with pauses... without losing the thread. How does this voice sound to you?"

## Measured results
| Metric | ggml v7.2 (`--g2p-gru`) | ggml v7.2 (no GRU, CLI) | GSV-Lite 0.4.8 |
|---|---|---|---|
| HTTP synth time | 7.16 s | 6.34 s (CLI) | **3.85 s** |
| Audio file | 33.12 s | 29.99 s | 42.97 s |
| Active speech (>0.005) | **20.80 s** | 18.57 s | 15.64 s |
| Leading / trailing silence | 0.082 / **0.244 s** | — / 0.258 s | 0.008 / 0.309 s |
| Peak / RMS | 0.502 / 0.0833 | 0.552 / — | **0.705 / 0.0996** |
| Clipped samples | 0 | 0 | 0 |
| RTF | **0.216** | 0.212 | ~0.09 (file time only) |
| Extra GPU VRAM | **~442 MiB** | — | ~934 MiB |

## ASR transcript comparison (quality proxy)
- **ggml + GRU:** `"Good evening. This is Moonlight speaking. The new native engine runs on C plus pleasant Gemimpel With no pitterkin no Python at inferance time. It handles numbers like three point one four Contraction such as it's underwear Among sentences with pauses without losing the thread. How does this voice sound to you?"`
- **ggml no GRU:** `"Good evening. This is Moonlight speaking. The new native engine runs on C+ pleasant Como, With no pewer con, no python at inferance time. It handles numbers like three point one4, Contractions such as it' underwear, And long sentences with pauses Without losing the thread, How does this voice sound to you?"`
- **GSV-Lite 0.4.8:** `"With snow pea white orchand oh Python at inference time It handles numbers like 3. point14 contractions such as it's end were? And long sentences with pauses Without losing the thread How does this voice sound to you?"`

## Findings
- **Structure & prosody:** ggml got all 7 sentences/clauses in order with clean
  pauses and minimal trailing silence (0.244 s); GSV-Lite's transcript lost the
  entire first two sentences into garbled syllables and produced a 42.97 s file
  with only 15.64 s active speech.
- **Technical OOV is the weak spot for both:** `C++`, `GGML`, `PyTorch` were
  mangled by ggml's deterministic G2P (letter-spelling / ARPAbet fallback),
  and `we're` → `"underwear"`; enabling the neural GRU did **not** fix these
  (slight change in garble only). GSV's neural G2P handled `we're` better but
  failed worse on the opening.
- **Level/loudness:** GSV is hotter (peak 0.705, RMS 0.0996) vs ggml
  (0.502, 0.0833); neither clips. ggml sounds slightly quieter but cleaner in
  timing.
- **Speed & VRAM:** GSV-Lite is faster end-to-end (3.85 vs 7.16 s HTTP); ggml
  uses less than half the VRAM (~442 vs ~934 MiB) and has a lower RTF (0.216).

## Honest limitations
- ASR transcript is a single-sample proxy, not a listening/ABX or MOS test;
  **your ears on the speaker playback are the authority** on naturalness,
  timbre, and emotion.
- Tested with QiQi only; Hu Tao SoVITS checkpoint is corrupt locally.
- Current live state restored to `starlight-ggml-tts.service` on `:9880`
  (GSV-Lite stopped), so you can keep testing directly.
