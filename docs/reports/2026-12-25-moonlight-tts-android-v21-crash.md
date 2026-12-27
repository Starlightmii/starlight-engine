# Moonlight TTS v2.1.0 Android APK — crash audit (2026-12-25)

## Device / install
- Device: `dd89fda1` (CPH2745, arm64-v8a, USB ADB)
- APK: `/home/starlight/Downloads/MoonlightTTS-v2.1-arm64-apk.zip` →
  `MoonlightTTS-v2.1-arm64.apk`, `adb install -r` → Success
- Installed: `com.starlight.moonlight.tts`, `versionName=2.1.0-hf-direct`,
  `versionCode=210`, `primaryCpuAbi=arm64-v8a`
- `apksigner verify`: v3 verified (`CN=Moonlight TTS, OU=Starlight, O=Starlightmii`)

## Crash (reproduced twice, identical)
`adb shell am start -n com.starlight.moonlight.tts/.MainActivity` → immediate
FATAL EXCEPTION on main thread, no UI rendered:

```
java.lang.UnsatisfiedLinkError: dlopen failed: cannot locate symbol
"ggml_compute_forward_mul_mat_tiled" referenced by
".../com.starlight.moonlight.tts--.../base.apk!/lib/arm64-v8a/libmoonlight_tts.so"
  at java.lang.System.loadLibrary(System.java:1764)
  at com.starlight.moonlight.tts.NativeEngine.<clinit>(NativeEngine.java:5)
  at com.starlight.moonlight.tts.MainActivity.lambda$buildTuningTab$9(MainActivity.java:403)
  at com.starlight.moonlight.tts.MainActivity.buildTuningTab(MainActivity.java:401)
  at com.starlight.moonlight.tts.MainActivity.buildRootLayout(MainActivity.java:205)
  at com.starlight.moonlight.tts.MainActivity.onCreate(MainActivity.java:110)
```
First crash PID 19455, second PID 19557.

## Root cause
`lib/arm64-v8a/libmoonlight_tts.so` (2,808,200 B, ~2.7 MB) is the **only**
native library in the APK. `aarch64-linux-gnu-nm -D -u` shows three unresolved
ggml symbols:
- `ggml_compute_forward_mul_mat_tiled`
- `ggml_compute_forward_mul_mat_id_tiled`
- `ggml_tiled_wdata_size`

The APK does **not** bundle `libggml-cpu.so` / `libggml-base.so` / `libggml.so`,
so Android's dynamic linker cannot resolve them at `System.loadLibrary`.
Meanwhile our local ARM64 cross-build (`gsv2-ggml-arm64-build`, ggml 1.3.0,
commit `1b7fc2e`) **does** export all three from `libggml-cpu.so`, so the
`.so` was built expecting an external/shared ggml library that was omitted
from the APK packaging.

## Fix required on the APK build side
Either:
1. Bundle the ARM64 `libggml-cpu.so`, `libggml-base.so`, `libggml.so` (16 KB
   page-aligned, uncompressed) into `lib/arm64-v8a/` alongside
   `libmoonlight_tts.so`, **or**
2. Link `libmoonlight_tts.so` statically against ggml so it has zero
   unresolved ggml symbols.

Then rebuild, v3-sign, `zipalign -P 16`, and `adb install -r`.

## Other issues found (not crash causes)
1. **HF 1-tap voice download blocked:** preset repo
   `starlightmii/moonlight-tts-gguf` returns HTTP 401 (private/absent) and no
   HF token is configured on ArchSTAR. The 10 packed GGUF/BIN files exist
   locally in `gsv2-ggml-build/`; `upload_gguf_to_hf.sh` needs
   `huggingface_hub` auth (`HF_TOKEN` or `huggingface-cli login`) before the
   phone can pull them.
2. **No voice assets on phone:** the 3 public HF preset repos
   (`gptsovits-retrain-artifacts`, `moonlight-tts-qiqi`, `moonlight-tts-mi`)
   hold raw `.ckpt`/`.pth` + ref WAVs, while the app discovers `.gguf/.bin/.dict`
   files — so those presets alone won't give playable voices.
3. **Transient USB disconnect during logcat capture** (`adb: no devices/emulators
   found` once, device reappeared seconds later) — host/USB stability, not app.
4. APK 16 KB alignment claim not independently re-verified here (`zipalign` not
   installed; `apksigner` v3 check passed).
