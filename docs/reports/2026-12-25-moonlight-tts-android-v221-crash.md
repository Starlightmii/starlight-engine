# Moonlight TTS v2.2.1 Android APK — install & crash audit (2026-12-25)

## Install
- Device: `dd89fda1` (OnePlus CPH2745IN, arm64-v8a, USB ADB)
- `adb install -r MoonlightTTS-v2.2.1-arm64.apk` → **Success**
- `versionName=2.2.1-aurora-glass`, `versionCode=221`, `primaryCpuAbi=arm64-v8a`

## v2.1 UnsatisfiedLinkError: confirmed fixed
Extracted `lib/arm64-v8a/libmoonlight_tts.so` from v2.2.1 APK and checked with
`aarch64-linux-gnu-nm -D -u`: **0 unresolved `ggml_*` symbols**; only
`__android_log_print` + 3 weak Android scudo/bionic symbols. No Java
`UnsatisfiedLinkError` in logcat.

## New crash: native SIGSEGV during dlopen constructors (reproduced)
`adb shell am start -n com.starlight.moonlight.tts/.MainActivity` → process
dies within ~2 s (PID 19800, no process alive afterward):

```
F/libc    (19800): Fatal signal 11 (SIGSEGV), code 1 (SEGV_MAPERR), fault addr 0x0 (read)
F/DEBUG   (19908): Cause: null pointer dereference
F/DEBUG   (19908): Cmdline: com.starlight.moonlight.tts
F/DEBUG   (19908): ABI: 'arm64', Process uptime: 2s
F/DEBUG   (19908):   #00 pc .../base.apk (offset 0x1c000)
F/DEBUG   (19908):   #01 pc .../base.apk (offset 0x1c000)
F/DEBUG   (19908):   #02 pc .../base.apk (offset 0x1c000)
F/DEBUG   (19908):   #03 pc .../base.apk (offset 0x1c000)
F/DEBUG   (19908):   #04 linker64 (__dl_soinfo::call_constructors()+612)
F/DEBUG   (19908):   #05 linker64 (__dl_do_dlopen(...)+1208)
F/DEBUG   (19908):  ...
F/DEBUG   (19908):   #17 com.starlight.moonlight.tts.NativeEngine.<clinit>+10
F/DEBUG   (19908):   #23 MainActivity.lambda$buildTuningTab$11+16
F/DEBUG   (19908):   #29 MainActivity.buildTuningTab+330
F/DEBUG   (19908):   #31 MainActivity.buildRootLayout+548
F/DEBUG   (19908):   #33 MainActivity.onCreate+136
```
Tombstones: `/data/tombstones/tombstone_01`, `tombstone_02`
(local copy: `/tmp/opencode/tombstone_02`).

## Interpretation for the APK builder
The linker successfully resolves all symbols now, then runs `.init_array`
static constructors inside `libmoonlight_tts.so` (`call_constructors`), where a
**null pointer is dereferenced** (fault addr `0x0000000000000000`, read).
`.init_array` has 48 bytes = 3 static constructors (relocated at load time).
The crash happens during `System.loadLibrary` from `NativeEngine.<clinit>`,
still in `MainActivity.buildTuningTab` → `onCreate`, so the UI never renders.

Likely causes to check in the native static initializers:
- A global/static object constructed before `JNI_OnLoad` or before Android
  `liblog`/allocator/ggml init is ready, dereferencing a null pointer.
- A static ggml backend/device/context registration with an uninitialized
  global pointer (particularly after the newly added tiled matmul integration).
- Calling into JNI/JVM or Android API from a `.init_array` constructor.

Build with `-Wl,-z,max-page-size=16384` and retain symbols/frame pointers
(`-fno-omit-frame-pointer`) to get an exact source line from tombstone backtrace.

## Outstanding (not crash causes)
- HF 1-tap voice download still requires `HF_TOKEN` / `huggingface_hub login`
  and uploading the 10 GGUF/BIN files to `starlightmii/moonlight-tts-gguf`
  (repo returns 401 without auth).
- `serve_lan_voices.sh` was not started; no LAN voice pull tested yet.
