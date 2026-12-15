"""Module 1+9: Audio Capture Layer — PipeWire-friendly mic capture.

Opens system DEFAULT input (device=None) at native sample rate,
resamples to 16kHz mono internally, converts to int16 for wake models.
PipeWire sees the stream → pavucontrol shows live levels.
"""

import numpy as np
import sounddevice as sd
import logging
import os
import json
import time
import sys
from pathlib import Path
from typing import Optional, Tuple
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"audio"))
import native_aec

try:
    from .atomic_preferences import read_json, update_json
except ImportError:
    from atomic_preferences import read_json, update_json

logger = logging.getLogger("moonlight.capture")

# Persistent mic device preference (survives restart). The in-place PortAudio
# hot-swap corrupts the heap and SIGABRTs the whole voice loop (native crash in
# PipeWire stream teardown), so device changes are applied via a CLEAN RESTART
# that re-runs start() honoring this pref. Conversation memory persists via JSONL.
def _mic_state_path():
    root = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not root.is_absolute():
        root = Path.home() / ".local/state"
    return str(root / "starlight/mic-device.json")


_DEFAULT_MIC_PREF_PATH = _mic_state_path()
_LEGACY_MIC_PREF_PATH = "/tmp/starlight_mic_device.json"
_MIC_PREF_EXPLICIT = bool(os.environ.get("STARLIGHT_MIC_PREF"))
MIC_PREF_PATH = os.environ.get("STARLIGHT_MIC_PREF") or _DEFAULT_MIC_PREF_PATH


def _device_pref(value):
    if type(value) is int:
        return value if value >= 0 else None
    if type(value) is str:
        value = value.strip().lower()
        if value in ("default", "analog", "bluetooth"):
            return value
        if value.isascii() and value.isdigit() and len(value) <= 8:
            return int(value)
    return None



def _punch_capture_gains() -> None:
    """Re-apply analog capture gain controls.

    2026-09-01 (kernel 7.1.9): amixer writes made BEFORE a capture stream is
    open are silently ignored by the ALC257 — the codec ADC amp keeps its mute
    bit (codec#0 Node 0x07 Amp-In vals 0x97) and every chunk arrives as digital
    zeros (meter reads pre-zero audio as fine, Silero sees 0.0). Verified: the
    same writes DO stick when a capture stream is open. So we punch the
    controls right after opening the stream. Idempotent, best-effort.
    """
    import subprocess
    # Calibrated 2026-09-02 v2 (live-verified): the original recal (boosts OFF,
    # Capture 30) was 4x too quiet on this unit — ambient 0.0055 rms, Silero
    # gate never crossed 0.13 even on direct speech, wake models starved
    # (moonlight deaf). Fix = re-enable Internal Mic Boost +10dB and Capture
    # 37, PA source 15%: ambient ~0.023 rms, speech matches the wake training
    # clips (median int16 rms ~1600). Clipping NOT reintroduced (old broken
    # profile was Capture 63 + BOTH boosts ≈ +80dB).
    for cmd in (
        ["sset", "Mic Boost", "0"],
        ["sset", "Internal Mic Boost", "1"],
        ["sset", "Capture", "37"],
        ["sset", "Digital", "120"],
    ):
        try:
            subprocess.run(["amixer", "-c", "0"] + cmd,
                           capture_output=True, timeout=2)
        except Exception:
            pass


class _SoundcardStream:
    """Adapter: wraps a `soundcard` (PipeWire-native) recorder so it exposes the
    same interface as sounddevice.InputStream — .read(n) -> (data, overflowed),
    .stop(), .close().

    WHY: PortAudio's ALSA backend has a native heap-corruption bug (SIGABRT /
    glibc malloc assertion) when capturing from ANY PipeWire-routed node —
    Bluetooth headsets and aggregate devices. It only survives on the direct
    ALSA hardware mic. `soundcard` talks to PipeWire natively (ctypes, no
    PortAudio) and captures from Bluetooth cleanly. Reproduced standalone:
    PortAudio on buds = SIGABRT; soundcard on buds = clean.
    """

    def __init__(self, mic, samplerate: int, channels: int):
        import soundcard as sc  # PipeWire-native, installed in the voice venv
        self._mic = mic
        self._samplerate = samplerate
        self._channels = channels
        # recorder() is a context manager; enter it now so .record() works.
        self._rec = mic.recorder(samplerate=samplerate, channels=channels)
        self._rec.__enter__()
        # Warm-up read (250ms, discarded): punching gain controls before any
        # successful read wedges the stream (first .read() blocks forever —
        # seen 2026-09-01 as CAPTURE-WD restart loops). A completed read first,
        # THEN the control punch, keeps data flowing (verified live).
        self._closed = False
        try:
            self._rec.record(numframes=max(1, samplerate // 4))
        except BaseException:
            self.close()
            raise

    def read(self, numframes: int):
        # soundcard returns float32 in [-1,1], shape (numframes, channels).
        data = self._rec.record(numframes=numframes)
        return data, False  # no overflow flag from soundcard

    def stop(self):
        pass  # soundcard has no separate stop; close() handles teardown

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self._rec.__exit__(None, None, None)
        except Exception:
            pass


class AudioCapture:
    """Capture audio from system default input via PipeWire."""

    def __init__(self, target_rate: int = 16000, chunk_ms: int = 16):
        self.device = None           # system default → PipeWire
        self.native_rate = None       # queried at start (44100 or 48000 on ALC257)
        self.target_rate = target_rate
        self.channels = 1
        self.chunk_ms = chunk_ms
        self.stream = None
        self.running = False
        self.rms_meter = 0.0
        self.peak_meter = 0.0
        # DEAD-MIC GUARD (2026-10-18): sample the first ~5s after every
        # stream (re)open; mean RMS under the floor = the device is
        # delivering digital silence (muted mixer, broken PipeWire
        # aggregate). Log LOUD once so it can never hide as "quiet room".
        self._rms_guard_stream = None
        self._rms_guard_n = 0
        self._rms_guard_sum = 0.0
        self._rms_guard_peak = 0.0
        self._rms_guard_done = False
        self.chunks_per_sec = 0
        self._chunk_count = 0
        self._last_stat_time = 0
        self._fallback_attempted = False
        # MIC SETTINGS (2026-08-18): device list cache + queued hot-switch.
        # THREAD-SAFETY: PortAudio must NOT be called from the HTTP thread
        # while the capture stream is active (heap corruption). So list_inputs()
        # returns a cache built at start(), and set_device() only QUEUES the
        # switch — read_chunk() (audio thread) applies it.
        self._device_cache = []
        self._pending_switch = None
        self._device_label = "analog"
        # BACKEND SELECT (2026-08-18): "portaudio" (default, direct ALSA hw mic)
        # or "soundcard" (PipeWire-native, required for Bluetooth — PortAudio
        # SIGABRTs on PipeWire-routed nodes). Set by start() based on device kind.
        self._backend = "portaudio"
        self._sc_mic = None  # soundcard.Microphone when backend == "soundcard"
        self._native_route = None
        self._device_name = ""
        self._device_kind = "analog"
        # CAPTURE-FREEZE WATCHDOG (2026-09-01): stream.read() on the analog
        # mic can block FOREVER (observed 3h+ freeze, service 'active',
        # UI bars frozen — PortAudio/PipeWire wedge). The watchdog thread in
        # main.py polls last_chunk_age_s() and restarts the loop on staleness.
        self._last_chunk_ts = time.time()

    # ── MIC SETTINGS (2026-08-18) ─────────────────────────────────
    @staticmethod
    def load_pref():
        """Read durable preference, with a read-only fallback to the legacy file."""
        paths = [Path(MIC_PREF_PATH)]
        if not _MIC_PREF_EXPLICIT and str(paths[0]) == _DEFAULT_MIC_PREF_PATH:
            paths.append(Path(_LEGACY_MIC_PREF_PATH))
        for path in paths:
            try:
                value = _device_pref(read_json(path).get("device"))
                if value is not None:
                    return value
            except (OSError, ValueError, TypeError):
                continue
        return None

    @staticmethod
    def save_pref(pref):
        """Atomically save intent; never change the live capture from this thread."""
        selected = _device_pref(pref)
        if selected is None:
            return False
        try:
            update_json(MIC_PREF_PATH, lambda saved: {**saved, "device": selected})
            return True
        except OSError as exc:
            if getattr(exc, "committed", False):
                raise
            logger.error("[CAPTURE] microphone preference could not be saved (%s)", type(exc).__name__)
            return False

    def _resolve_pref(self, pref):
        """Resolve a physical cached device; default is resolved only in start()."""
        pref = _device_pref(pref)
        cache = [device for device in self._device_cache if device.get("kind") != "monitor"]
        if type(pref) is int:
            return next((device for device in cache if device["idx"] == pref), None)
        if pref in ("bluetooth", "analog"):
            return next((device for device in cache if device["kind"] == pref), None)
        return None

    def list_inputs(self) -> list:
        """Enumerate usable input devices (CACHED — safe from any thread)."""
        if self._device_cache:
            return list(self._device_cache)
        if self.running:
            return []  # never query PortAudio concurrently with an active capture
        try:
            self._device_cache = self._enumerate()
        except Exception:
            self._device_cache = []
        return self._device_cache

    def _enumerate(self) -> list:
        """Actually query PortAudio. Call only at start / from audio thread."""
        out = []
        for i, d in enumerate(sd.query_devices()):
            if d.get("max_input_channels", 0) <= 0 or d["max_input_channels"] >= 32:
                continue
            name = d.get("name", "")
            low = name.lower()
            if "monitor" in low:
                continue
            if any(k in low for k in ("buds", "bluetooth", "bluez", "airpods", "headset")):
                kind = "bluetooth"
            elif any(k in low for k in ("built-in", "analog", "alc", "internal", "hda", "pch")):
                kind = "analog"
            elif "monitor" in low:
                kind = "monitor"
            else:
                kind = "other"
            out.append({"idx": i, "name": name,
                        "rate": int(d["default_samplerate"]),
                        "channels": d["max_input_channels"], "kind": kind})
        return out

    def current_device(self) -> dict:
        return {"device": self._device_label, "idx": self.device,
                "native_rate": self.native_rate, "running": self.running}

    def set_device(self, pref) -> dict:
        """Persist a validated input choice; the caller applies a clean restart.

        No PortAudio or PipeWire query/open is performed by this HTTP-thread path.
        System default is resolved on the capture startup thread.
        """
        selected = _device_pref(pref)
        if selected is None:
            return {"status": "error", "error": "Device must be default, analog, bluetooth, or a nonnegative input index"}
        if selected == "default":
            name = "System default input"
        else:
            hit = self._resolve_pref(selected)
            if hit is None:
                return {"status": "error", "error": "The selected physical input is not present in the capture device list"}
            name = hit["name"]
        try:
            saved = self.save_pref(selected)
        except OSError as exc:
            return {"status": "error", "error": "Device preference save result is unconfirmed; inspect it before retrying",
                    "committed": bool(getattr(exc, "committed", False))}
        if not saved:
            return {"status": "error", "error": "Failed to persist device preference"}
        logger.info("[CAPTURE] Device preference saved; a clean restart will apply it")
        return {"status": "ok", "device": selected, "name": name,
                "note": "persisted; applying via clean restart"}

    def _apply_pending_switch(self):
        """Apply a queued device switch. Called ONLY from the audio thread."""
        pref = self._pending_switch
        self._pending_switch = None
        try:
            cache = self._enumerate()  # fresh list (audio thread — safe)
            self._device_cache = cache
            if isinstance(pref, int):
                hit = next((d for d in cache if d["idx"] == pref), None)
            elif pref == "bluetooth":
                hit = next((d for d in cache if d["kind"] == "bluetooth"), None)
            else:
                hit = next((d for d in cache if d["kind"] == "analog"), None)
            if not hit:
                logger.warning(f"[CAPTURE] switch to {pref!r}: device gone, keeping current")
                return
            # Close current stream, reopen on the new device
            if self.stream:
                try:
                    self.stream.stop()
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
            self.device = hit["idx"]
            self.native_rate = int(hit["rate"])
            self._device_label = str(pref)
            native_chunk = int(self.native_rate * self.chunk_ms / 1000)
            self.stream = sd.InputStream(
                device=self.device, samplerate=self.native_rate,
                channels=self.channels, dtype="float32", blocksize=native_chunk)
            self.stream.start()
            _punch_capture_gains()
            self.running = True
            logger.info(f"[CAPTURE] Switched to [{hit['idx']}] '{hit['name']}' rate={self.native_rate}")
        except Exception as e:
            logger.error(f"[CAPTURE] device switch failed: {e} — restoring analog")
            try:
                self._device_label = "analog"
                self.device, dev_info = self._pick_input_device()
                if dev_info is not None:
                    self.native_rate = int(dev_info["default_samplerate"])
                    native_chunk = int(self.native_rate * self.chunk_ms / 1000)
                    self.stream = sd.InputStream(
                        device=self.device, samplerate=self.native_rate,
                        channels=self.channels, dtype="float32", blocksize=native_chunk)
                    self.stream.start()
                    self.running = True
            except Exception as e2:
                logger.error(f"[CAPTURE] restore failed: {e2}")

    def _pick_input_device(self):
        """Pick the physical analog mic, NOT the PipeWire 'default' aggregate.

        PipeWire's 'default'/'pipewire' devices report in_ch=128 and return
        all-zero audio under sounddevice (broken aggregate). Enumerate and
        prefer the built-in analog input. Bluetooth headsets are avoided
        (low gain, latency) unless nothing else exists.
        """
        try:
            devices = sd.query_devices()
        except Exception:
            return None, None

        analog_idx, bt_idx = None, None
        for i, d in enumerate(devices):
            if d.get("max_input_channels", 0) <= 0:
                continue
            name = d.get("name", "").lower()
            # Skip broken PipeWire aggregates (huge channel counts)
            if d["max_input_channels"] >= 32:
                continue
            is_analog = any(k in name for k in
                            ("built-in", "analog", "alc", "internal", "hda", "pch"))
            is_bt = any(k in name for k in ("buds", "bluetooth", "bluez", "airpods", "headset"))
            if is_analog and analog_idx is None:
                analog_idx = i
            elif is_bt and bt_idx is None:
                bt_idx = i

        idx = analog_idx if analog_idx is not None else bt_idx
        if idx is None:
            return None, None
        return idx, devices[idx]

    def start(self):
        """Start audio capture on the physical analog mic (PipeWire-routed)."""
        # Build the device cache FIRST (safe here — stream not open yet).
        try:
            self._device_cache = self._enumerate()
        except Exception:
            self._device_cache = []

        # HONOR PERSISTED DEVICE PREF (2026-08-18): a mic change is applied via
        # clean restart (in-place PortAudio swap SIGABRTs the process). If the
        # user picked a device, resolve it here and use it instead of analog.
        pref = self.load_pref()
        if pref == "default":
            try:
                info = sd.query_devices(kind="input")
                if int(info.get("max_input_channels", 0)) <= 0:
                    raise RuntimeError("System default has no input channels")
                self.device = None
                self.native_rate = int(info["default_samplerate"])
                self._device_label = "default"
                self._device_name = str(info.get("name") or "")
                self._device_kind = "default"
                self._open_stream()
                return
            except Exception as exc:
                logger.warning("[CAPTURE] System default unavailable (%s); using physical fallback", type(exc).__name__)
                pref = None
        if pref is not None:
            hit = self._resolve_pref(pref)
            if hit is not None:
                self.device = hit["idx"]
                self.native_rate = int(hit["rate"])
                self._device_label = str(pref)
                self._device_name = hit["name"]
                self._device_kind = hit.get("kind", "analog")
                logger.info(
                    f"[CAPTURE] Persisted pref {pref!r} → [{hit['idx']}] "
                    f"'{hit['name']}' rate={self.native_rate} kind={self._device_kind}"
                )
                self._open_stream()
                return
            logger.warning(f"[CAPTURE] persisted pref {pref!r} not found, using analog")

        # Prefer the physical analog input over the broken 'default' aggregate
        dev_idx, dev_info = self._pick_input_device()
        if dev_idx is not None and dev_info is not None:
            self.device = dev_idx
            self._device_label = "analog"
            self._device_name = dev_info["name"]
            self._device_kind = "analog"
            # 2026-09-01: ALC257 capture at 44.1/48k is bass-mangled (20-60Hz
            # rumble, no speech band) — regression after kernel 7.1.9 (Aug 26).
            # 16k capture verified clean (gate 0.998, wake 0.976, ASR perfect).
            # PipeWire reconfigures the hw to the client rate, so requesting
            # 16k through PipeWire gives clean audio AND feeds the wake models
            # their native rate with zero resampling.
            self.native_rate = 16000
            logger.info(
                f"[CAPTURE] Selected input [{dev_idx}] '{dev_info['name']}' "
                f"rate={self.native_rate} ch={dev_info['max_input_channels']}"
            )
        else:
            # Fall back to system default
            try:
                info = sd.query_devices(kind="input")
                self.native_rate = int(info["default_samplerate"])
                logger.info(
                    f"[CAPTURE] Default input: '{info['name']}' "
                    f"rate={self.native_rate} ch={info['max_input_channels']}"
                )
            except Exception as e:
                logger.warning(f"[CAPTURE] No default input ({e}), trying device 0")
                self.native_rate = 44100
                self.device = 0
                self._fallback_attempted = True

        native_chunk = int(self.native_rate * self.chunk_ms / 1000)
        self._open_stream()

    def _find_soundcard_mic(self):
        """Match self._device_name to a `soundcard` Microphone (PipeWire-native).

        soundcard sees PipeWire source nodes by name/id. We match on the device
        name (e.g. 'realme Buds Wireless 3') or fall back to the default mic.
        2026-09-01: monitors are NEVER acceptable fallbacks (capturing the
        speaker monitor hears TTS, not the user), and the built-in analog mic
        is matched by its stable PipeWire node id when names don't align.
        """
        try:
            import soundcard as sc
        except Exception as e:
            logger.error(f"[CAPTURE] soundcard not available: {e}")
            return None
        mics = [m for m in sc.all_microphones() if not getattr(m, "ismonitor", False)]
        def physical_default():
            try:
                chosen = sc.default_microphone()
                return chosen if chosen is not None and not getattr(chosen, "ismonitor", False) else None
            except Exception:
                return None
        if self._device_label == "default":
            return physical_default() or (mics[0] if mics else None)
        want = (self._device_name or "").lower()
        # exact-ish name match first
        for m in mics:
            nm = (getattr(m, "name", "") or "").lower()
            mid = (getattr(m, "id", "") or "").lower()
            if want and (want in nm or want in mid or nm in want):
                return m
        # stable node-id match for the built-in analog mic (PortAudio names
        # like 'HDA Intel PCH: ALC257 Analog' never substring-match PipeWire's
        # 'Built-in Audio Analog Stereo')
        if self._device_kind == "analog":
            for m in mics:
                if "alsa_input.pci-0000_00_1f.3" in (getattr(m, "id", "") or ""):
                    return m
        # bluetooth keyword match
        for m in mics:
            mid = (getattr(m, "id", "") or "").lower()
            if "bluez" in mid or "bluetooth" in mid:
                return m
        # last resort: default mic
        return physical_default() or (mics[0] if mics else None)

    def _open_stream(self):
        """Open + start the capture stream on self.device/self.native_rate.

        BACKEND SELECT: `soundcard` (PipeWire-native) first for EVERY device —
        it keeps the mic node alive inside PipeWire (a direct PortAudio hw grab
        starves PipeWire: mic node vanishes, system default falls back to the
        speaker monitor). Bluetooth REQUIRES soundcard anyway (PortAudio
        SIGABRTs on PipeWire nodes). PortAudio remains as fallback for analog.
        """
        native_chunk = int(self.native_rate * self.chunk_ms / 1000)

        # soundcard backend (PipeWire-native) — preferred for all devices.
        mic = self._find_soundcard_mic()
        if mic is not None and native_aec.enabled():
            route=None
            stream=None
            try:
                # Never publish the playback route before the exact cleaned
                # capture source has been opened and warmed successfully.
                import soundcard as sc
                route=native_aec.NativeRoute(mic.id).start()
                cleaned=next((x for x in sc.all_microphones()
                              if x.id==route.source and not getattr(x,"ismonitor",False)),None)
                if cleaned is None:raise RuntimeError("Cleaned source not available to soundcard")
                stream=_SoundcardStream(cleaned,samplerate=self.native_rate,channels=self.channels)
                if self._device_kind=="analog":_punch_capture_gains()
                route.activate()
                self.stream=stream
                self._native_route=route
                self._backend="soundcard-native-aec"
                self._sc_mic=cleaned
                self.running=True
                logger.info("[CAPTURE] Native PipeWire WebRTC route active")
                return
            except Exception as exc:
                if stream is not None:stream.close()
                if route is not None:route.close()
                logger.warning("[CAPTURE] Optional native AEC unavailable (%s); using normal capture",type(exc).__name__)
        if mic is not None:
            try:
                self.stream = _SoundcardStream(
                    mic, samplerate=self.native_rate, channels=self.channels)
                # codec ADC mute clears only when controls are written with a
                # capture stream open (kernel 7.1.9) — punch AFTER the open.
                if self._device_kind == "analog":
                    _punch_capture_gains()
                self._backend = "soundcard"
                self._sc_mic = mic
                self.running = True
                logger.info(
                    f"[CAPTURE] Stream started (soundcard/PipeWire): "
                    f"'{getattr(mic,'name',mic.id)}' native={self.native_rate}Hz "
                    f"ch={self.channels} dtype=float32 "
                    f"chunk={native_chunk} → target={self.target_rate}Hz"
                )
                return
            except Exception as e:
                logger.error(f"[CAPTURE] soundcard open failed: {e} — trying PortAudio")
        else:
            logger.error("[CAPTURE] no soundcard mic matched — trying PortAudio")

        if self._device_kind in ("bluetooth", "default"):
            # PortAudio is only a physical-input fallback for routed devices.
            self._device_kind = "analog"
            self._device_label = "analog"
            dev_idx, dev_info = self._pick_input_device()
            if dev_idx is None or dev_info is None:
                raise RuntimeError("No physical microphone is available for capture fallback")
            if dev_idx is not None and dev_info is not None:
                self.device = dev_idx
                self.native_rate = 16000  # 44.1/48k capture is bass-mangled on ALC257 (2026-09-01)
                self._device_name = dev_info["name"]
                native_chunk = int(self.native_rate * self.chunk_ms / 1000)

        # PortAudio path (analog hardware mic).
        try:
            self.stream = sd.InputStream(
                device=self.device,        # None = PipeWire default
                samplerate=self.native_rate,
                channels=self.channels,
                dtype="float32",
                blocksize=native_chunk,
            )
            self.stream.start()
            self._backend = "portaudio"
            if self._device_kind == "analog":
                _punch_capture_gains()
            self.running = True
            logger.info(
                f"[CAPTURE] Stream started (portaudio): device={self.device} "
                f"native={self.native_rate}Hz chunk={native_chunk} "
                f"→ target={self.target_rate}Hz"
            )
        except Exception as e:
            logger.error(f"[CAPTURE] Failed to open default: {e}")
            if not self._fallback_attempted:
                logger.warning("[CAPTURE] Falling back to ALSA device 0")
                self.device = 0
                self._fallback_attempted = True
                self.stream = sd.InputStream(
                    device=0,
                    samplerate=self.native_rate,
                    channels=self.channels,
                    dtype="float32",
                    blocksize=native_chunk,
                )
                self.stream.start()
                self._backend = "portaudio"
                self.running = True
                logger.info("[CAPTURE] Fallback to device 0 started")
            else:
                raise

    def read_chunk(self) -> Tuple[np.ndarray, float]:
        """Read one chunk, resample to 16kHz, return (int16_chunk, rms).

        Returns:
            int16_chunk: np.ndarray of shape (chunk_samples,) dtype int16
            rms: float RMS level of the chunk (0.0-1.0)
        """
        # A native route is tied to its explicit physical devices.
        # Device preferences are applied through a clean service restart.
        if self._native_route is not None and self._pending_switch is not None:
            self._pending_switch=None
            logger.warning("[CAPTURE] Native AEC device change requires restart")
        if self._pending_switch is not None:
            self._apply_pending_switch()
        if not self.stream:
            raise RuntimeError("Capture not started")
        route=self._native_route
        if route is not None and not route.active():
            # Never treat a dead cleaned source as usable raw microphone.
            # Leave the stale heartbeat for the service watchdog.
            time.sleep(.08)
            raise RuntimeError("Native AEC route lost")
        native_chunk = int(self.native_rate * self.chunk_ms / 1000)
        data, overflowed = self.stream.read(native_chunk)
        if route is not None and not route.active():
            raise RuntimeError("Native AEC route lost during capture")
        # freeze-watchdog heartbeat: a successful read means the audio thread
        # is alive. If this stops advancing while running=True, the blocking
        # read has wedged (PortAudio/PipeWire) and the watchdog restarts us.
        self._last_chunk_ts = time.time()

        # Handle overflow
        if overflowed:
            logger.debug("[CAPTURE] overflow detected")

        # Mono: take first channel
        if data.ndim > 1:
            data = data[:, 0]

        # Resample native_rate → target_rate
        if self.native_rate != self.target_rate:
            resampled = self._resample(data, self.native_rate, self.target_rate)
        else:
            resampled = data

        # RMS meter (float32, before int16 conversion)
        self.rms_meter = float(np.sqrt(np.mean(resampled ** 2)))
        self.peak_meter = float(np.max(np.abs(resampled)))

        # DEAD-MIC GUARD: reset sampling whenever the stream object changes
        # (start / device switch / restore), then evaluate ONCE after ~5s.
        if self._rms_guard_stream is not self.stream:
            self._rms_guard_stream = self.stream
            self._rms_guard_n = 0
            self._rms_guard_sum = 0.0
            self._rms_guard_peak = 0.0
            self._rms_guard_done = False
        if not self._rms_guard_done:
            self._rms_guard_n += 1
            self._rms_guard_sum += self.rms_meter
            if self.peak_meter > self._rms_guard_peak:
                self._rms_guard_peak = self.peak_meter
            guard_target = max(1, int(5000.0 / self.chunk_ms))
            if self._rms_guard_n >= guard_target:
                self._rms_guard_done = True
                mean = self._rms_guard_sum / self._rms_guard_n
                src = self._device_name or self._device_label
                if mean < 0.0005:
                    logger.warning(
                        "[CAPTURE] MIC APPEARS DEAD: mean rms=%.5f peak=%.5f "
                        "over first %d chunks (~5s) — device=%r rate=%s "
                        "ch=%d backend=%s. Digital silence is reaching the "
                        "pipeline: check mixer mute/gain (amixer), routing "
                        "(wpctl status), or a broken PipeWire aggregate "
                        "(all-zero input).",
                        mean, self._rms_guard_peak, self._rms_guard_n,
                        src, self.native_rate, self.channels, self._backend)
                else:
                    logger.info(
                        "[CAPTURE] mic health OK: mean rms=%.4f peak=%.4f "
                        "over first %d chunks (~5s), device=%r",
                        mean, self._rms_guard_peak, self._rms_guard_n, src)

        # Convert to int16
        int16_chunk = (np.clip(resampled, -1.0, 1.0) * 32767).astype(np.int16)

        # Stats
        self._chunk_count += 1
        now = time.time()
        if now - self._last_stat_time >= 5.0:
            self.chunks_per_sec = self._chunk_count / (now - self._last_stat_time)
            logger.info(
                f"[CAPTURE] chunks/s={self.chunks_per_sec:.1f} "
                f"rms={self.rms_meter:.4f} peak={self.peak_meter:.4f}"
            )
            self._chunk_count = 0
            self._last_stat_time = now

        return int16_chunk, self.rms_meter

    def last_chunk_age_s(self) -> float:
        """Seconds since the last successful chunk read (watchdog input).

        Updated by read_chunk on every successful stream.read; a large value
        while running=True means the PortAudio blocking read has wedged.
        """
        return time.time() - self._last_chunk_ts

    def _resample(self, data: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
        """Linear interpolation resample (fast, good enough for speech)."""
        if sr_in == sr_out:
            return data
        n_out = int(len(data) * sr_out / sr_in)
        indices = np.linspace(0, len(data) - 1, n_out)
        return np.interp(indices, np.arange(len(data)), data)

    def stop(self):
        """Release capture and native route even if an individual stop fails."""
        self.running = False
        stream, self.stream = self.stream, None
        route, self._native_route = self._native_route, None
        if stream is not None:
            try:
                stream.stop()
            except Exception as exc:
                logger.warning("[CAPTURE] Stream stop failed (%s); closing it", type(exc).__name__)
            finally:
                try:
                    stream.close()
                except Exception as exc:
                    logger.warning("[CAPTURE] Stream close failed (%s)", type(exc).__name__)
        if route is not None:
            try:
                route.close()
            except Exception as exc:
                logger.warning("[CAPTURE] Native route cleanup failed (%s)", type(exc).__name__)
        logger.info("[CAPTURE] Stopped")

    def native_aec_active(self):
        return bool(self._native_route and self._native_route.active())

    def native_aec_healthy(self):
        route=self._native_route
        return route is None or route.graph_ready()

    def stats(self) -> dict:
        return {
            "device": self.device,
            "device_label": self._device_label,
            "native_rate": self.native_rate,
            "target_rate": self.target_rate,
            "rms": round(self.rms_meter, 4),
            "peak": round(self.peak_meter, 4),
            "chunks_per_sec": round(self.chunks_per_sec, 1),
            "native_aec": (self._native_route.status() if self._native_route else
                           {"active":False,"requested":native_aec.enabled()}),
            "running": self.running,
        }
