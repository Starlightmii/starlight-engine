# Moonlight TTS v2.3.1 — install, crash fix & LAN voice server (2026-12-25)

## Install & launch
- Device `dd89fda1` (OnePlus CPH2745IN, arm64-v8a, USB ADB)
- `adb install -r MoonlightTTS-v2.3.1-arm64.apk` → Success
- `versionName=2.3.1-aurora-pro`, `versionCode=221`→`231`, `primaryCpuAbi=arm64-v8a`
- Launch: `adb shell am start -n com.starlight.moonlight.tts/.MainActivity`
  → **PID 21201 alive after 4 s, zero entries in `logcat -b crash`**
- App log: `nativeloader ... libmoonlight_tts.so ... ok`,
  `I/MoonlightTTS: Engine created: threads=4 max_seq=512 target_rms=0.105`

## v2.2.1 SIGSEGV fix independently verified
Extracted `lib/arm64-v8a/libmoonlight_tts.so` (2.42 MB) from the v2.3.1 APK:
- `DT_NEEDED`: `liblog.so`, `libm.so`, `libdl.so`, `libc.so` (no `libc++_shared`, no `libggml*.so`)
- `aarch64-linux-gnu-nm -D -u`: **0 `ggml_*`, 0 `scudo`, 0 `__ndk1`** undefined symbols
- `apksigner verify`: passed (v3)

## LAN voice transfer (no HF login)
- Started `serve_lan_voices.sh 8000` (background PID 474386) serving
  `/run/media/starlight/Data Storage/starlight-native-build/gsv2-ggml-build`
  at `http://10.151.252.73:8000`
- Phone is `10.151.252.4/24` (same subnet; ping OK). Initial `curl` from phone
  failed (http=000) because UFW blocked inbound TCP 8000.
- Added bounded rule: `sudo ufw allow from 10.151.252.0/24 to any port 8000 proto tcp`
- Phone re-test: **HTTP 200** from `10.151.252.73:8000/qiqi_t2s_q8_0.gguf`.
- Note: Python `http.server` ignores `Range` requests and transfers ~0.5 MB/s
  over this Wi-Fi (~223 MB of Voice+Zero Two assets ≈ several minutes).

## Phone steps
In **Voices → ArchSTAR Wi-Fi LAN**: set URL `http://10.151.252.73:8000`,
tap **Test LAN**, then **Pull Both (LAN)**.

## Still pending
- Hugging Face 1-tap upload needs `HF_TOKEN` / `huggingface_hub login` on
  ArchSTAR (`starlightmii/moonlight-tts-gguf` returns 401 without auth).
- Host-side live TTS remains `starlight-ggml-tts.service` v8.1 CUDA on `:9880`
  (Zero Two default + QiQi).
