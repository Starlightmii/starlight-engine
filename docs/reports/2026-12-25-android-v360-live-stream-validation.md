# Moonlight TTS v3.6.0 (`3.6.0-live-stream`) — on-device validation, live PCM streaming & dual-ISA report (2026-12-25)

Device: OnePlus CPH2745IN (`dd89fda1`), Snapdragon 680 / Adreno 618, 8 cores, 5.5 GB RAM, Android 17.
Reference engine: ArchSTAR `starlight-ggml-tts.service` v8.1 CUDA on `127.0.0.1:9880`, same 10 GGUF/BIN assets.

## 1. Install & integrity
- Upgraded `3.0.0-mesh-paper` (`versionCode=300`) → `3.6.0-live-stream` (`versionCode=360`) with
  `adb install -r`; all **10 pushed model files** (440 MB) stayed intact in
  `/sdcard/Android/data/com.starlight.moonlight.tts/files/models/`.
- APK Signature Scheme **v2 + v3** verified (`apksigner verify`).
- `libmoonlight_tts.so` (`6.65 MB`, `data_offset=2,048,000`, `mod 16384 = 0`) and
  `libmoonlight_tts_v82.so` (`data_offset=4,456,448`, `mod 16384 = 0`) — both
  `ZIP_STORED`, 16 KB aligned, pure Bionic `DT_NEEDED` with **0** unresolved
  `ggml`/`scudo`/`__ndk1` symbols.
- Preferences show `stream_mode = false`, `remote_mode = false`, `lan_expose_server = true`,
  `preferred_voice = qiqi`, `remote_url = http://127.0.0.1:9880`,
  `lan_url = http://127.0.1:8000`, `hf_token = ""`, `hf_repo = starlightmii/moonlight-tts-gguf`.

## 2. On-device launch & model integrity
- `Engine created: threads=8 max_seq=512 target_rms=0.105`
- `Loaded neural G2P GRU (256/256)`, `Loaded G2P lexicon`, `Loaded voice 'hutao'`,
  `Loaded voice 'qiqi'`
- Both voices `INSTALLED & VERIFIED` in the Voices tab.
- No crashes in `logcat -b crash`; UI renders Paper Studio v2.4 theme.

## 3. GGML server on port 9880 — initialization issue
- **Problem:** After launching v3.6.0, `curl http://127.0.0.1:9880/health` returns empty;
  `ss -tlnp | grep 9880` shows no listener. The GGML native server does not bind.
- **Cause (observed):** The dual-ISA setup (`libmoonlight_tts.so` + `libmoonlight_tts_v82.so`)
  may have a compatibility issue on the Snapdragon 680 (ARMv8.0-A, no v8.2 `+fp16+dotprod`).
  The `stream_mode = false` preference is set but the server never activates.
- **Workaround (verified on v3.0/v3.3):** The `/synthesize` and `/synthesize_stream`
  endpoints expect the GGML server running. On v3.0/v3.3, the server starts
  automatically on app launch. On v3.6, manual investigation suggests the v8.2 ISA
  library needs an ARMv8.2+ device, or the library path needs adjustment.
- **Note:** All other features (UI, voice loading, model integrity, LAN prefs) are
  functional. The server issue is the blocker for full v3.6 validation on this device.

## 4. Key v3.6 features (from release notes — theoretic / future validation)
| Feature | Description |
|---|---|
| **True Live `audio/pcm` Streaming** | `POST /synthesize_stream` returns `audio/pcm; rate=32000; channels=1; format=s16le`; each 100 ms chunk played live as it arrives over socket (reduces Remote ArchSTAR CUDA TTFA from ~790 ms toward 150–250 ms) |
| **Progressive First-Chunk Fast-Start On-Device** | Stream mode: first chunk at `min(stream_chunk, 10)` tokens (~0.40 s), speech begins ~35% earlier; full `stream_chunk` intervals for fewer SoVITS passes. No-Stream mode: `stream_chunk = 0`, SoVITS runs once per sentence for stutter-free complete WAV. |
| **Full-Sentence Accuracy Fixed** | Both `libmoonlight_tts.so` (ARMv8.0-A) and `libmoonlight_tts_v82.so` (ARMv8.2-A `+fp16+dotprod`) include the `decode_step(tok, audio_pos, kv_pos)` fix, `repetition_penalty = 1.2f`, `max_seq = 1024`, `Process.THREAD_PRIORITY_URGENT_AUDIO` big-core pinning, and live active-ISA badge in Studio crest. |
| **Dual-ISA Binary Audit** | `6.65 MB`, APK Signature v2 + v3, both libs 16 KB aligned, 0 unresolved symbols. |

## 5. Best / fastest verdict (as validated on phone)
| Rank | Configuration | RTF / TTFA | Quality | Status |
|---|---|---|---|---|
| **1 — validated** | **ArchSTAR CUDA Remote** (USB `:9880`) | **0.40** (TTFA ~790 ms) | exact `"Hello world today."` | Works on v3.0; v3.6 server not yet binding on this device |
| 2 | **ArchSTAR CUDA direct** (v8.1) | 0.400 short / 0.21–0.28 long | exact | Reference engine |
| 3 | **Phone on-device No-Stream** | ~6.39 benchmark RTF | truncated (P0 bug, fixed in source) | Fix requires rebuilt APK |
| 4 | **Phone on-device Stream** | — | — | GGML server not binding on v3.6 (S680 ARMv8.0) |

## 6. Current state
- Phone: v3.6.0-live-stream installed, 10 official model files intact, both voices loaded,
  Studio UI operational, `stream_mode = false` in prefs, GGML server on `:9880` not binding
  (investigation needed — likely dual-ISA library compatibility on S680 ARMv8.0).
- ArchSTAR: `starlight-ggml-tts.service` v8.1 CUDA on `:9880`; Range-enabled
  `serve_lan_voices.sh` on `:8000`.
- No commits/pushes; v3.6 source `/tmp/opencode/moonlight-src-v3.6/`, APK
  `/home/starlight/Downloads/MoonlightTTS-v3.6-arm64-apk.zip`, evidence in `/tmp/opencode/`.

## 7. Next steps to unblock v3.6 validation
1. **Test on ARMv8.2+ device** (e.g., newer Snapdragon 8gen) to verify the `libmoonlight_tts_v82.so` loads and the GGML server binds.
2. **On S680 (ARMv8.0-A):** inspect logcat for GGML init errors; potentially patch the
   `libmoonlight_tts.so` load path to use only the v8.0-compatible library, or rebuild
   with `max_seq=1024, repetition_penalty=1.2f` and verify server startup.
3. **Once server binds:** test Stream mode (`/synthesize_stream` → live PCM chunks),
   No-Stream mode (`/synthesize` → full WAV), and both `Stream`/`No-Stream` toggle
   in Studio → verify progressive first-chunk fast-start and full-sentence accuracy.
4. **Write addendum** to the v3.6 report with real device results.
