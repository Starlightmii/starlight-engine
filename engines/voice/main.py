"""Pipeline main: wire all pre-ASR modules + HTTP debug server.

Event flow:
  MIC → AEC → VAD → Wake → CommandBuffer → SpeakerVerify → ASR

Run:
  python main.py                # full pipeline
  python main.py --test-mic     # just test mic capture
  python main.py --test-vad     # mic + VAD only
"""

import sys
import os
import time
import json
import ipaddress
import secrets
import logging
import threading
import subprocess
import wave as _wave
import numpy as np
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import urlparse
import urllib.request

from typing import Any

# Add this dir to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mic_capture import AudioCapture
from aec_filter import EchoCanceller
from vad_engine import VADEngine
from vad_gate_firered import VADGateFireRed  # FireRedVAD (omnivad) — the ONLY VAD (user directive 2026-10-18); VADEngine = its turn-end timing state machine
from wakeword import WakeWordDetector
import wake_words as _WW
from command_buffer import CommandBuffer
from semantic_vad import SemanticVAD
from verifier import SpeakerVerifier
from barge_in import BargeInController
from backchannel import BackchannelPlayer
from live_asr import make_live_asr_stream
from turn_trace import begin_turn as _trace_begin, mark as _trace_mark, end_turn as _trace_end, current_key as _trace_key
from mic_lease import Grant, MicLease
from speech_scheduler import SpeechLease
from caption_session import CAPTIONS
import power_modes
import power_runtime
import wake_lock
import voice_controls
import persona as delivery
try:
    from vad_metrics import VADTelemetry
except ImportError:
    VADTelemetry = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("moonlight.pipeline")

# ── Config ──────────────────────────────────────────────
CONFIG = {
    "audio": {
        "target_rate": 16000,
        "chunk_ms": 80,
    },
    "aec": {"enabled": True},
    "vad": {
        "silence_threshold": 0.9,  # legacy fixed threshold (used when semantic off)
        "speech_confidence": 0.5,  # raised 0.35→0.5 (2026-09-12): this room's
        # ambient floor passes the old 0.35 gate — noise drove phantom
        # conversation triggers + fake live partials that then died at the
        # energy gate = "hears garbage, never answers". 0.5 rejects the
        # fan/TV band; real speech still scores 0.85+.
        # P3 (Phase 8): semantic VAD — complete thought fires after 0.3s silence,
        # incomplete thought holds the mic up to 1.2s. Requires ASR partials
        # during recording (LiveASR streaming provides them).
        "semantic_enabled": True,
        "enabled": True,  # F5 VAD switch: off = pipeline ignores speech entirely
        "semantic_min_silence": 0.2,   # complete → fire after this much silence
                                       # (0.3→0.2, 2026-09-12 latency pass; raise
                                       # via POST :8760/config if it cuts mid-word)
        "semantic_max_hold": 1.2,      # incomplete → hold mic up to this long
    },
    "vad_gate": {
        # FireRedVAD Stream-VAD via omnivad (2026-09-18 swap from Silero).
        # These thresholds map to omnivad.OmniStreamVAD constructor params.
        # Calibrate in 18k RMS noise: capture 60s room noise → measure prob p99;
        # capture 60s owner speech → measure prob p01; set threshold between.
        "speech_on": 0.50,           # omnivad threshold (smoothed_prob >= this)
        "warmup_frames": 6,           # ~60ms DFSMN settling (6 frames @ 100Hz)
        "smooth_window_size": 5,       # causal moving-average window (frames)
        "pad_start_frame": 5,         # extend confirmed start backward by N frames
        "min_speech_frame": 8,        # 80ms min speech to confirm START
        "min_silence_frame": 20,      # 200ms min silence to confirm END
        "silence_floor": 0.001,       # normalized RMS under this = dead air:
                                      # skip NCNN entirely (0 disables)
    },
    "backchannel": {
        # ChatGPT Advanced Voice style: while the user speaks, she stays quiet
        # and drops short engagement acks ("mm-hmm", "yeah") into their pauses —
        # never talking over them, replying only after the full utterance.
        #
        # OFF by default (2026-10-17, user request: "remove those fast replies
        # like aah, yahh, yes — they create mess with ASR"). The acks are
        # played on the SAME speakers the mic hears: the mute window covers
        # playback + 150ms of ring-out, and speaker/room tail beyond that still
        # reached the command buffer, so ASR transcribed "yeah"/"mm-hmm" as
        # part of the user's command. She also self-triggered on them (see the
        # wake flush). One POST /config {"backchannel":{"enabled":true}}
        # brings them back — the rest of the knobs stay live for that.
        "enabled": False,
        "trigger_silence": 0.5,     # s of user pause before an ack plays
        "cooldown": 4.0,            # min s between two backchannels
        "max_per_utterance": 3,     # don't overdo it
        "min_utterance": 2.0,       # only after user has spoken this long
    },
    "wake": {
        # zero_two lowered to 0.15 (2026-08-16): after mic gain fix (56%), live
        # zero_two scores dropped below 0.3 and it stopped triggering. Measured
        # false-positive ceiling on ALL negatives (moonlight speech, general
        # speech, zero_two negs) = 0.023 → 0.15 keeps a 6x safety margin.
        "threshold": {"moonlight": 0.22, "zero_two": 0.08},
        "consecutive_frames": 1,  # single hit enough (ONNX discrimination is strong)
        "cooldown": 3.0,  # 3s cooldown between triggers
        "models_dir": os.path.expanduser("~/.hermes/moonlight-voice/data/wakeword_models"),
    },
    "verify": {
        "threshold": 0.02,            # Lowered — scores 0.02-0.16 on real audio with 30% mic gain
        "cache_seconds": 120.0,       # Cache verify for 2min (was 30s) — less rejections during conversation
        "embedding_path": os.path.expanduser("~/.hermes/moonlight-voice/data/biometrics/starlight_embedding.pt"),
    },
    "barge_in": {
        # P2 (Phase 8): adaptive echo guard — the trigger is
        # max(leak_floor, leak_baseline * leak_multiplier), learned live from
        # playback echo. Static threshold is now just a soft floor, so it can
        # drop back down without false-triggering on her own voice.
        "rms_threshold": 0.06,          # soft floor (adaptive guard dominates)
        "rms_duration": 0.3,            # spec: sustained 300ms
        "leak_multiplier": 1.5,         # spec: trigger at 1.5x leak baseline
        # leak_floor raised 0.03 -> 0.06 (2026-08-16): this room's ambient noise
        # peaks at clean-RMS ~0.049, which exceeded the old 0.03 floor and
        # false-triggered barge-in, cutting her speech mid-sentence. 0.06 sits
        # above ambient but well below real speech, so genuine interrupts still
        # work. The startup-window force-learning also adapts the baseline up.
        "leak_floor": 0.06,             # minimum effective threshold
    },
    "command_buffer": {
        "max_duration": 30.0,
    },
    # F5 switches (2026-09-11): voice_loop off = wake still hears you but the
    # assistant never thinks/replies; llm_stream off = batch reply; predict off
    # = skip proactive hints. vad.enabled off = pipeline ignores speech.
    "voice_loop": True,
    # Chat-panel audio replies (2026-09-12): typed /chat gets text AND spoken
    # audio when on; text-only when off. Switch lives on the F5 board.
    "chat_speak": True,
    "mic_user_muted": False,  # durable explicit user preference
    "mic_muted": False,  # effective assistant-input gate, see _loop
    # WHO muted and WHEN. A boolean alone could not distinguish "the STT page
    # legitimately holds the mic" from "a TUI died while holding it" -- a dead
    # holder leaves the dashboard permanently deaf with no way back.
    "mic_muted_owner": None,
    "mic_muted_by": None,
    "mic_muted_at": 0.0,
    "llm_stream": True,
    "llm_reasoning": True,
    "predict": False,
    # ASR-WAKE MODE (2026-10-17, user spec): True = FireRed (omnivad) decides
    # speech vs silence and opens turns; the TRANSCRIPT decides whether she
    # answers, via the editable wake words (wake_words.py). False = the older
    # audio-model gate (ONNX wake detector opens turns). Default True: the
    # user does not use the audio wake model to listen.
    "listen_all": True,
    # Fast replies: canned in-persona answers to small talk ("yes", "thanks",
    # greetings) short-circuiting the LLM. OFF by default (2026-10-17, user
    # request — same "fast replies" complaint as the backchannel acks): they
    # hijacked short utterances before the model ever saw them, so "yes" came
    # back canned while real questions went to the LLM. One POST /config
    # {"fast_reply": true} restores them.
    "fast_reply": False,
    # F5 "ASR streaming partials" (2026-10-16): client-side gate on the live
    # partial transcription. Off = no live stream; the turn batch-transcribes
    # the buffered audio instead (works on both backends, unlike the legacy
    # :8766 server toggle this replaces).
    "asr_streaming": True,
}

# The MEASURED wake thresholds (CONFIG["wake"]["threshold"] above) are the one
# truth for "how sensitive is the wake word". The POST /config handlers used to
# hardcode their own pair and got both ends wrong:
#   · 1.0/1.0 as an "off" sentinel made her DEAF — no score can exceed 1.0,
#     so nothing triggered and the loop looked warm but deaf (the failure this
#     comment lives for);
#   · 0.3/0.3 on the way back de-tuned the measured config (false-positive
#     ceiling on all negatives is 0.023, so 0.22/0.08 carries a wide margin).
# Every handler restores these instead.
SYSMON_SPEAK_COOLDOWN_S = 900.0   # never voice one alert twice in 15 min
WAKE_TUNED = dict(CONFIG["wake"]["threshold"])
WAKE_NEVER = 1.0     # "scoring must never fire on its own" sentinel, used ONLY
                     # while listen-all bypasses scoring entirely


def _wake_words_state() -> dict:
    """The active wake words for /stats — the editable list she answers to."""
    try:
        return _WW.get_wake_words()
    except Exception:
        return {}

# ── Event log (ring buffer) ────────────────────────────
MIC_MUTE_LEASE_S = 20.0     # a mute must be renewed within this window
_MIC_WATCHDOG_STARTED = False
_MIC_LOCK = threading.Lock()
# The mic mute is a FENCED LEASE (2026-10-18, mic_lease.py): only the token
# holder can renew or release it, and mute is DERIVED from lease.owner().
# CONFIG["mic_muted"] is a cached view of that, kept for the many readers.
MIC_LEASE = MicLease(ttl_s=MIC_MUTE_LEASE_S)
_MIC_GRANTS: "dict[str, Grant]" = {}   # owner name -> their fencing token


def _mic_lease_watchdog() -> None:
    """Expire transient panel ownership, but never an explicit saved mute.

    A dead panel must not leave the assistant deaf forever. The fencing
    token and live lease owner are the source of transient ownership.
    The durable user preference is independent of this watchdog.
    """
    global _MIC_WATCHDOG_STARTED
    if _MIC_WATCHDOG_STARTED:
        return
    _MIC_WATCHDOG_STARTED = True

    def _run():
        while True:
            time.sleep(2.0)
            try:
                with _MIC_LOCK:
                    # A renewal can arrive while this watchdog waits for the
                    # lock. Revalidate and update the cached view atomically.
                    if not CONFIG.get("mic_muted"):
                        continue
                    if MIC_LEASE.owner() is not None:
                        continue  # live holder (heartbeat renewed): keep muted
                    if CONFIG.get("mic_user_muted", False):
                        CONFIG["mic_muted"] = True
                        CONFIG["mic_muted_owner"] = "user"
                        CONFIG["mic_muted_by"] = "user"
                        _MIC_GRANTS.clear()
                        continue
                    owner = CONFIG.get("mic_muted_owner") or "unknown"
                    CONFIG["mic_muted"] = False
                    CONFIG["mic_muted_owner"] = None
                    CONFIG["mic_muted_by"] = None
                    CONFIG["mic_muted_at"] = 0.0
                    _MIC_GRANTS.clear()
                logger.warning(
                    "[MIC] released expired mic lease (owner=%s, ttl=%.0fs)"
                    " -- voice loop regained the microphone",
                    owner, MIC_MUTE_LEASE_S)
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_run, name="mic-lease-watchdog", daemon=True).start()


TTS_PLAYING_STUCK_S = 60.0   # local is_playing this old → verify with TTS server
_TTS_WATCHDOG_STARTED = False


def _selected_tts_base() -> str:
    from tts_endpoints import get_tts_config
    return get_tts_config()["base_url"].rstrip("/")


def _tts_playing_watchdog() -> None:
    """Clear a barge_in.is_playing latch whose playback never reported done.

    Same failure family as the mic-mute lease above: every wake trigger and
    turn open is guarded by `not barge_in.is_playing`, but
    set_tts_playing(True) runs BEFORE synthesis enqueues audio while
    set_tts_playing(False) runs only after tts_wait_done. Any exception in
    between -- a crashing fallback ack / sysmon speak, a TUI
    {"playing": true} push whose matching false never arrived -- left the
    latch stuck True forever: the voice loop went permanently deaf with
    nothing in the log, exactly like the stuck-mute symptom.

    Recovery: when the latch is old, ask the TTS server's GET /playing (the
    truth used by _sysmon_speak) and clear only when it reports idle. If the
    server says it is genuinely playing, the timer is refreshed instead.
    """
    global _TTS_WATCHDOG_STARTED
    if _TTS_WATCHDOG_STARTED:
        return
    _TTS_WATCHDOG_STARTED = True

    def _run():
        while True:
            time.sleep(5.0)
            try:
                pl = PIPELINE
                if pl is None:
                    continue
                with pl._tts_state_lock:
                    if not pl.barge_in.is_playing:continue
                    since = getattr(pl, "_tts_playing_since", 0.0)
                    lease = getattr(pl,"_tts_lease",None)
                    target = (getattr(lease,"endpoint",None)
                              or getattr(pl,"_tts_endpoint",None) or _selected_tts_base())
                if not since or (time.time() - since) < TTS_PLAYING_STUCK_S:
                    continue
                if lease and (time.time()-since)<240.0:
                    continue
                try:
                    with urllib.request.urlopen(
                            f"{target}/playing", timeout=2) as r:
                        playback = json.loads(r.read())
                    if (not isinstance(playback,dict)
                            or type(playback.get("playing")) is not bool):
                        continue  # missing state cannot prove the acoustic latch idle
                    server_playing = (playback["playing"] or bool(playback.get("busy"))
                                      or bool(playback.get("pending_segments"))
                                      or bool(playback.get("waiting_gap")))
                except Exception:  # noqa: BLE001
                    continue  # server unreachable: do not guess
                if server_playing:
                    with pl._tts_state_lock:
                        if pl._tts_lease is lease and pl._tts_playing_since==since:
                            pl._tts_playing_since = time.time()
                    continue
                age = time.time() - since
                with pl._tts_state_lock:
                    if pl._tts_lease is not lease or pl._tts_playing_since!=since:
                        continue
                    pl.set_tts_playing(False)
                logger.warning(
                    "[BARGE] cleared stuck is_playing latch after %.0fs — "
                    "TTS server reports idle; wake/turn-open restored", age)
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_run, name="tts-playing-watchdog",
                     daemon=True).start()


from voice_diagnostics import VOICE_DIAGNOSTICS, number as diagnostic_number

EVENT_LOG = []
EVENT_LOCK = threading.Lock()


def log_event(name: str, data: dict):
    entry = {"event": name, "timestamp": time.time(), "data": data}
    with EVENT_LOCK:
        EVENT_LOG.append(entry)
        if len(EVENT_LOG) > 100:
            EVENT_LOG.pop(0)
    if name=="STTFinal" and data.get("source")=="caption":
        logger.info("EVENT: STTFinal source=caption (not persisted)")
    else:
        logger.info(f"EVENT: {name} {json.dumps(data, default=str)[:120]}")


def _assistant_sleeping():
    from brain.self_control import sleeping
    return sleeping()


def _activity_snapshot():
    from brain.activity import snapshot
    from desktop.terminal import pending
    data=snapshot()
    from desktop.observer import snapshot as desktop_snapshot
    data["desktop"] = desktop_snapshot()
    from brain.self_control import snapshot as assistant_snapshot
    data["assistant"]=assistant_snapshot()
    from brain import provider,universal
    data["provider"]=provider.status()
    data["provider"]["agent_mode"]="universal" if universal.enabled() else "legacy"
    data["configured_provider"] = data["provider"]
    from runtime_telemetry import stamp
    data["telemetry"] = stamp()
    data["assistant"]["wake_listener"]=bool(
        data["assistant"]["sleeping"] and not CONFIG.get("mic_muted")
        and CONFIG.get("vad",{}).get("enabled",True))
    try:
        data["pending_approvals"]=[{"id":r["id"],"expires":r["expires"]} for r in pending()]
    except (OSError,ValueError,RuntimeError):
        data["pending_approvals"]=None
    from desktop.access import status as access_status
    data["permissions"]={**access_status(),
                         "pending_count":len(data["pending_approvals"])
                         if data["pending_approvals"] is not None else None}
    return data


def _get_llm_mode_safe() -> str:
    """Current LLM mode for /config echo (2026-09-21 model switch)."""
    try:
        from realtime_voice import get_mode
        return get_mode()
    except Exception:
        return "unknown"


def _asr_config_block() -> dict:
    """Effective ASR routing for /config (TUI F5 + Live STT read this)."""
    try:
        from live_asr import get_asr_config, STATE_FILE
        cfg = get_asr_config()
        cfg["state_file"] = STATE_FILE
        return cfg
    except Exception:
        return {}


def _llm_config_block() -> dict:
    """Effective LLM routing for /config (TUI F5 reads this)."""
    try:
        from llm_endpoints import get_llm_config
        from brain import provider,universal
        cfg=get_llm_config()
        cfg["provider_status"]=provider.status()
        cfg["local_model_status"]=cfg["provider_status"].get("local",{})
        cfg["agent_mode"]="universal" if universal.enabled() else "legacy"
        return cfg
    except Exception:
        return {}


_PIPELINE = None   # module handle to the running pipeline (ASR slot handoff)


def _asr_live_on() -> bool:
    """F5 "ASR streaming partials": stream live partials during a turn."""
    return bool(CONFIG.get("asr_streaming", True))


def _asr_stream_flags() -> dict:
    """F5 ▸ LISTENING live-ASR switches (service_asr runtime gate):
    VAD-gated streaming + smart endpoint. Defaults echo the env."""
    try:
        from service_asr import get_stream_flags
        return get_stream_flags()
    except Exception:
        return {"vad_gate": True, "smart_endpoint": True}


# ── Pipeline ────────────────────────────────────────────
def _gpu_stats(admission):
    """The monitor and socket cache have independent sampling clocks."""
    gpu = admission.get("gpu")
    if not gpu or not admission.get("fresh"):
        return {}
    used, free, total = (gpu[k] for k in ("used_mib", "free_mib", "total_mib"))
    return {"gpu": {"vram_used_gb": used / 1024, "vram_free_gb": free / 1024,
                    "vram_reserved_gb": gpu.get("reserved_mib", max(0,total-used-free)) / 1024,
                    "vram_total_gb": total / 1024, "util_pct": gpu.get("util_pct"),
                    "source": gpu.get("source"), "parts": gpu.get("parts"),
                    "sample_sequence": admission.get("sample_sequence"),
                    "sample_age_s": admission.get("sample_age_s")}}


class VoicePipeline:
    def __init__(self):
        import time as _t0
        self._t0 = _t0.time()  # tui4 uptime_s
        self._tui4_cache: dict = {}  # sysrow telemetry cache (2s TTL)
        self.capture = AudioCapture(
            target_rate=CONFIG["audio"]["target_rate"],
            chunk_ms=CONFIG["audio"]["chunk_ms"],
        )
        self.aec = EchoCanceller(
            sample_rate=CONFIG["audio"]["target_rate"],
            enabled=CONFIG["aec"]["enabled"],
        )
        self.vad = VADEngine(
            silence_threshold=CONFIG["vad"]["silence_threshold"],
            speech_confidence=CONFIG["vad"]["speech_confidence"],
            semantic_enabled=CONFIG["vad"].get("semantic_enabled", False),
            semantic_min_silence=CONFIG["vad"].get("semantic_min_silence", 0.3),
            semantic_max_hold=CONFIG["vad"].get("semantic_max_hold", 1.2),
        )
        # Wake-path VAD gate (2026-09-18): FireRedVAD Stream-VAD via omnivad
        # (NCNN, bundled model, zero PyTorch). DFSMN stateless — no LSTM state
        # tensor, built-in smoothing + hysteresis. False alarm rate 2.69% vs
        # Silero's 9.41% (5.8x fewer phantom triggers in 18k RMS noise).
        # Fails fast if omnivad is not installed (Silero fallback retired 2026-09-19).
        # VADEngine below is the POST-WAKE command VAD: a pure timing state
        # machine over this gate's verdict (its own Silero model was removed
        # 2026-10-18 — FireRed is the only VAD).
        _gate_cfg = CONFIG.get("vad_gate", {})
        self.vad_gate = VADGateFireRed(
            speech_on=_gate_cfg.get("speech_on", 0.50),
            warmup_frames=_gate_cfg.get("warmup_frames", 6),
            smooth_window_size=_gate_cfg.get("smooth_window_size", 5),
            pad_start_frame=_gate_cfg.get("pad_start_frame", 5),
            min_speech_frame=_gate_cfg.get("min_speech_frame", 8),
            min_silence_frame=_gate_cfg.get("min_silence_frame", 20),
            silence_floor=_gate_cfg.get("silence_floor", 0.001),
        )
        if self.vad_gate._backend_name == "UNAVAILABLE":
            raise RuntimeError(
                "[VOICE] FireRedVAD backend unavailable — omnivad is not installed in the "
                "voice-loop venv. Install it: /opt/starlight-venvs/moonlight-v2/bin/pip install omnivad. "
                "The Silero fallback was retired 2026-09-19; failing loud instead of going deaf."
            )
        # MIC LAB tap (2026-09-02): while active, the loop appends post-AEC
        # chunks to _tap_chunks so /mic/record records EXACTLY what the wake
        # models hear (no pw-record divergence), and wake/clap/conversation
        # triggers are muted so saying the wake word during a take doesn't
        # fire the assistant.
        self._tap_chunks: "list | None" = None  # None = off, else list of int16 arrays
        # TAP WATCHDOG (2026-10-17): a Mic Lab record sets _tap_chunks and
        # the audio loop then SKIPS wake scoring + the VAD gate feed while it
        # is non-None. One interrupted take (client gone, thread died)
        # therefore muted the wake path FOREVER with no symptom other than
        # "she isn't listening" — the gate counters simply froze. Cap it.
        self._tap_since: float = 0.0
        self._tap_max_s: float = 120.0
        self.wake = WakeWordDetector(
            threshold=CONFIG["wake"]["threshold"],
            cooldown=CONFIG["wake"]["cooldown"],
            consecutive_frames=CONFIG["wake"].get("consecutive_frames", 1),
            models_dir=CONFIG["wake"]["models_dir"],
            vad_gate=self.vad_gate,
        )
        # VAD telemetry (2026-09-18): instrument the wake-path VAD gate
        # (FireRedVAD or Silero fallback) for false-alarm proxy, skip ratio,
        # and frame latency. Exposed via /debug/wake and VoicePipeline.stats().
        self.vad_telemetry: Any = None
        if VADTelemetry is not None:
            self.vad_telemetry = VADTelemetry(gate=self.vad_gate, wake_detector=self.wake)
            self.wake.vad_telemetry = self.vad_telemetry
        # Clap activation (GOAL.md M): double-clap wakes Moonlight.
        from clap_detector import ClapDetector
        clap_cfg = CONFIG.get("clap", {})
        self.clap = ClapDetector(
            claps_required=clap_cfg.get("claps_required", 2),
            window_s=clap_cfg.get("window_s", 1.6),
            enabled=clap_cfg.get("enabled", True),
        )
        self.cmd_buf = CommandBuffer(
            max_duration=CONFIG["command_buffer"]["max_duration"],
        )
        self.semantic_vad = SemanticVAD()
        self.verifier = SpeakerVerifier(
            threshold=CONFIG["verify"]["threshold"],
            cache_seconds=CONFIG["verify"]["cache_seconds"],
            embedding_path=CONFIG["verify"]["embedding_path"],
        )
        if CONFIG.get("verify", {}).get("enabled", False):
            self.verifier.load()
            if not self.verifier.enabled:
                logger.warning("Saved speaker verification preference could not be enabled.")
        self.barge_in = BargeInController(
            rms_threshold=CONFIG["barge_in"]["rms_threshold"],
            rms_duration=CONFIG["barge_in"]["rms_duration"],
            leak_multiplier=CONFIG["barge_in"].get("leak_multiplier", 1.5),
            leak_floor=CONFIG["barge_in"].get("leak_floor", 0.03),
        )
        bc = CONFIG.get("backchannel", {})
        self.backchannel = BackchannelPlayer(
            enabled=bc.get("enabled", True),
            trigger_silence=bc.get("trigger_silence", 0.5),
            cooldown=bc.get("cooldown", 4.0),
            max_per_utterance=bc.get("max_per_utterance", 3),
            min_utterance=bc.get("min_utterance", 2.0),
        )
        # Live ASR streaming (2026-08-16): transcribe WHILE the user speaks so
        # the final transcript is ready the instant silence is detected —
        # removes the ~0.4s post-silence re-transcription dead time.
        self._asr_switch_lock = threading.RLock()
        self.live_asr = make_live_asr_stream(on_partial=self._on_asr_partial)
        global _PIPELINE
        _PIPELINE = self          # mic handoff needs to release the ASR slot
        self._tts_stop_time = 0  # track when TTS stopped (for post-TTS cooldown)
        self._tts_playing_since = 0.0  # when is_playing last went True (stuck-latch watchdog)
        self._tts_state_lock = threading.RLock()
        self._tts_lease = None
        self._quiet_interrupts = 0
        self._capture_generation = 0
        self._live_asr_capture = None
        self._tts_endpoint = None
        self.tts_cooldown = 2.0  # seconds after TTS stops before wake resumes
        self.conversation_window = 10.0  # 10s conversation mode after TTS (no wake needed)
        self._conv_speech_streak = 0  # consecutive speech chunks (echo-proof auto-trigger)
        self._ambient_rms_ema = 0.0  # idle listen-all ambient floor (non-speech chunks only)
        self._listen_peak_rms = 0.0  # peak chunk RMS since the current speech streak began

        self.running = False
        self._thread = None
        self.post_wake = False
        self._sysmon_spoke: dict = {}   # alert key -> last spoken (cooldown)
        self.listen_all = bool(CONFIG.get("listen_all", True))
        from persona_preference import preferred_persona
        self.last_wake_persona = preferred_persona()
        self._last_wake_was_conversation = False
        self._heard_speech = False      # set when VAD hears speech during recording
        self._presence_acked = False    # presence ack played at wake
        self._attention_lapsed = False  # attention window closed with no speech
        # P0 (Phase 8): per-utterance ASR liveness guard. If VAD hears speech
        # but no ASR partial arrives within 5s, the ASR stream is dead/hung →
        # fire ASRTimeout, restart the service, and retry the turn (batch)
        # once the service is green again.
        self._speech_start_ts = 0.0     # when VAD first heard speech this turn
        self._asr_timed_out = False     # guard fired → batch-retry when green

        # N3/pre-roll: rolling buffer of recent audio chunks so speech spoken
        # during/right-after the wake word is not lost. The wake word uses a
        # 2s sliding window, so by the time it fires the user may have already
        # started (or finished) their command. Keep ~3s of pre-roll.
        from collections import deque
        self._pre_roll = deque(maxlen=max(1, int(0.8 * 1000 / CONFIG["audio"]["chunk_ms"])))  # 800 ms, actual capture chunk duration

        # Wire callbacks
        self.vad.semantic_vad = self.semantic_vad
        self.vad.endpoint_fn = self._smart_endpoint
        self.vad.on_speech_detected = lambda d: log_event("SpeechDetected", d)
        self.vad.on_silence_detected = self._on_silence

        self.cmd_buf.on_command_ready = self._on_command_ready

        self.wake.on_wake_detected = self._on_wake

        self.barge_in.on_barge_in = self._on_barge_in

    def start(self):
        """Start the pipeline."""
        logger.info("=== Moonlight Voice Pipeline Starting ===")

        # The shared microphone and echo cancellation stay up in every mode.
        self._power_gate = power_runtime.bind(self)
        self.aec.init()
        if not self.listen_all:
            self.wake.load_models()

        # P0 (Phase 8): ASR self-healing watchdog — pings the active backend's
        # health every 10s (service :8780/health/ready, or legacy :8766/health
        # when ASR_BACKEND=legacy); 3 consecutive misses → restart that unit.
        from asr_watchdog import ASRServiceWatchdog
        self.asr_watchdog = ASRServiceWatchdog(interval=10.0, max_misses=3,
                                               on_event=log_event)
        self.asr_watchdog.start()

        # System monitor (GOAL.md K/L): watches disk/VRAM/RAM/services,
        # auto-heals dead services, speaks warnings to Starlight when idle.
        from system_monitor import SystemMonitor
        self.sysmon = SystemMonitor(speak_fn=None)  # Diagnostics stay in the TUI; never interrupt speech.
        self.sysmon.start()

        # Heartbeat (GOAL.md M): spontaneous inner life — true-random moments
        # when idle. Checked every 60s by its own thread.
        from heartbeat import Heartbeat
        from brain import autopilot as autopilot_mod
        self.autopilot = autopilot_mod.get_autopilot()
        self.heartbeat = Heartbeat(
            speak_fn=self._sysmon_speak,           # reuse idle-only safe speaker
            snapshot_fn=lambda: self.sysmon.snapshot(),
            enabled=bool(CONFIG.get("heartbeat", {}).get("enabled", False)),
            autopilot_fn=lambda: self.autopilot.tick(self._sysmon_speak),
        )
        import threading as _th
        def _hb_loop():
            while self.running:
                try:
                    self.heartbeat.proactive_tick()
                except Exception as e:
                    logger.warning(f"[AUTOPILOT] error: {e}")
                try:
                    self.heartbeat.maybe_beat()
                except Exception as e:
                    logger.warning(f"[HEARTBEAT] error: {e}")
                time.sleep(60)
        prepare_asr = getattr(self.live_asr, "prepare", None)
        if prepare_asr is not None:
            prepare_asr()

        from desktop.observer import start as start_desktop_observer
        start_desktop_observer()
        try:
            from desktop.notifications import start_monitor
            start_monitor()
        except Exception as exc:
            logger.warning("[PIPELINE] notification monitor unavailable: %s", type(exc).__name__)
        try:
            from desktop.alarms import start_scheduler
            start_scheduler(callback=lambda text: self._sysmon_speak(text, "alarm"))
        except Exception as exc:
            logger.warning("[PIPELINE] alarm scheduler unavailable: %s", type(exc).__name__)
        # Start mic capture
        self.capture.start()

        self.running = True
        from playback_reference import PlaybackReference
        self._reference_capture = PlaybackReference(
            self.feed_tts_reference, self.aec.clear_reference,
            lambda: self.running and self.aec.enabled and not self.capture.native_aec_active()
                    and self.barge_in.is_playing,
            rate=CONFIG["audio"]["target_rate"], chunk_ms=CONFIG["audio"]["chunk_ms"])
        self._reference_capture.start()
        _th.Thread(target=_hb_loop, daemon=True, name="heartbeat").start()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        self._resource_stop = threading.Event()
        def resource_loop():
            from voice_loop import voice_load_alert_due, voice_count, kv_governor_tick, refresh_gpu_resources
            while self.running and not self._resource_stop.is_set():
                try:
                    refresh_gpu_resources()
                    if voice_load_alert_due():
                        log_event("voice_load_alert", {
                            "reason": "llm_context_degraded", "voices_loaded": voice_count()})
                    # Health HTTP calls and possible service restart must never
                    # run on the microphone capture/processing thread.
                    if not self.post_wake and not self.barge_in.is_playing:
                        kv_governor_tick(log_event=log_event)
                except Exception as exc:
                    logger.warning("[RESOURCE] budget poll failed: %s",exc)
                self._resource_stop.wait(3)
        self._resource_thread=threading.Thread(target=resource_loop,daemon=True,name="voice-resource-monitor")
        self._resource_thread.start()
        logger.info("=== Pipeline running ===")

    def _speak_voice_guard(self):
        """Spoken companion to the `voice_load_alert` event (user policy
        2026-09-23): when a 2nd TTS voice loads, tell the user out loud that
        the LLM's context budget is degraded until one is unloaded. Runs in
        a daemon thread — tts_speak blocks on synthesis+playback."""
        if wake_lock.speech_blocked():
            logger.info("[VOICEGUARD] speech suppressed by wake lock or disabled TTS; not queued")
            return
        try:
            from voice_loop import tts_speak
            voice = "qiqi"
            try:
                with urllib.request.urlopen("http://127.0.0.1:9880/health", timeout=2) as r:
                    loaded = json.loads(r.read()).get("voices_loaded") or []
                voice = loaded[0] if loaded else "qiqi"
            except Exception:
                pass
            tts_speak(
                "Low VRAM, sir — downsizing the KV cache.",
                voice, turn_id=None, seq=None,
            )
        except Exception as e:
            logger.warning(f"[VOICEGUARD] spoken alert failed: {e}")

    def _loop(self):
        """Main audio processing loop."""
        while self.running:
            try:
                # 1. Capture chunk
                chunk, rms = self.capture.read_chunk()

                # 2. AEC: cancel TTS echo
                clean_chunk = chunk if self.capture.native_aec_active() else self.aec.process(chunk)
                clean_rms = float(np.sqrt(np.mean((clean_chunk.astype(np.float32) / 32768.0) ** 2)))

                # The keyword listener consumes the same AEC-cleaned PCM. Never
                # feed an opted-out mic, a locked turn or a suspended ASR stream.
                gate = self._power_gate
                if gate.bypass_asr:
                    if not (CONFIG.get("mic_muted") or CONFIG.get("mic_user_muted")):
                        gate.feed(clean_chunk)
                    continue

                # A managed turn initially reserves speech without producing
                # audio. Do not train the acoustic echo detector on that quiet
                # reasoning phase. The VAD-based fresh-onset gate runs below.
                lease=self._tts_lease
                # RMS alone cannot distinguish a user from speaker echo or
                # ordinary room noise. For managed turns, use the native AEC
                # VAD gate or the confirmed-quiet VAD gate below. Legacy
                # unowned playback retains its existing detector.
                if (not CONFIG.get("mic_user_muted", False)
                        and self.barge_in.is_playing and lease is None):
                    if self.barge_in.check_barge_in(clean_rms):
                        self.barge_in.handle_barge_in()
                    # DO NOT run wake word detection during TTS — the TTS audio
                    # itself triggers false wakes (e.g. "Simon HK" loop).
                    # Only barge-in (loud user speech above TTS) can interrupt.
                # Panel mute (2026-09-12): F8 STT streams the mic straight to
                # ASR itself and the chat panel is keyboard input — while
                # either is open the voice loop must NOT wake, auto-record,
                # backchannel or produce ghost replies from env noise. Barge-in
                # above still works (chat audio replies stay interruptible).
                if CONFIG.get("mic_muted"):
                    self._reset_quiet_interrupt()
                    if self.cmd_buf.is_recording:
                        self.cmd_buf.cancel()
                    # Don't leave a zombie live-ASR stream behind the mute:
                    # the chunk feed sits below this gate, so a stream opened
                    # just before the mute would sit active-but-empty (TUI
                    # stuck on TRANSCRIBING) and hold the slot (2026-10-18).
                    if getattr(self.live_asr, "active", False):
                        try:
                            self.live_asr.cancel()
                        except Exception:
                            pass
                    continue

                caption_turn=getattr(self,"_caption_turn_token",None)
                if caption_turn and caption_turn!=CAPTIONS.token() and self.cmd_buf.is_recording:
                    self.cmd_buf.cancel()
                    self.live_asr.cancel()
                    self._caption_turn_token=None
                    self.post_wake=False
                    continue

                # 3. VAD: speech/silence — FireRed gate decides, VADEngine
                # times the turn end. 2026-10-18 SINGLE-FEED FIX: the gate was
                # fed from two places in listen-all (this branch AND
                # wakeword.check_wake) → its frame clock advanced at 2x real
                # time (hysteresis 80/200ms ran as 40/100ms); in gated mode it
                # could starve entirely when wake.mode != "onnx". Now exactly
                # one unconditional feed per chunk, before every consumer.
                self.vad_gate.process_chunk(
                    clean_chunk.astype(np.float32) / 32768.0)
                vad_result = self.vad.feed(
                    self.vad_gate.in_speech, self.vad_gate.last_prob)
                vad_state = vad_result["is_speech"]
                # F5 VAD switch: off = force silence, but a live recording must
                # still close (else cmd_buf hangs open).
                if not CONFIG["vad"].get("enabled", True):
                    vad_state = False
                    if self.cmd_buf.is_recording:
                        self._on_silence({"forced": True})

                # 4. Wake word detection — ONLY when TTS NOT playing AND post-TTS cooldown passed
                cooldown=getattr(self,"_active_tts_cooldown",self.tts_cooldown)
                in_tts_cooldown = (time.time() - self._tts_stop_time) < cooldown if self._tts_stop_time > 0 else False
                
                # Conversational mode: after TTS, stay listening for follow-ups (no wake needed)
                # ChatGPT Live Voice / Gemini Live approach — 10s window after TTS
                in_conversation = (time.time() - self._tts_stop_time) < self.conversation_window if self._tts_stop_time > 0 else False
                # MIC LAB tap: capture post-AEC audio for /mic/record takes.
                # While a take is live, ALL wake triggers are muted (recording
                # the wake word must not fire the assistant); the conv streak
                # still updates so pipeline state stays sane.
                chunks = None if gate.locked else self._tap_chunks
                if chunks is not None:
                    # watchdog: a take that outlived its cap (or whose
                    # request thread died) must not keep the wake path muted
                    if time.time() - self._tap_since > self._tap_max_s:
                        self._tap_chunks = None
                        chunks = None
                        log_event("MicLabTapStale", {"max_s": self._tap_max_s})
                        logger.warning(
                            "[MICLAB] stale tap cleared after %.0fs — "
                            "wake scoring was muted", self._tap_max_s)
                    else:
                        chunks.append(clean_chunk)
                else:
                    self._tap_maybe_trigger(vad_state, in_conversation,
                                            clean_chunk, in_tts_cooldown)
                if chunks is None:
                    if self.capture.native_aec_active():
                        self._check_native_interrupt(clean_chunk,vad_state,clean_rms)
                    self._check_quiet_interrupt(clean_chunk,vad_state)
                else:
                    self._reset_quiet_interrupt()
                # Sustained-speech requirement (2026-08-18): a single VAD blip
                # of residual speaker echo used to auto-trigger a new turn →
                # she transcribed her own voice → endless self-reply loop.
                # Require 3 consecutive speech chunks (~240ms) of REAL speech.
                if vad_state:
                    self._conv_speech_streak += 1
                else:
                    self._conv_speech_streak = 0
                if chunks is None:
                    self._wake_and_clap(vad_state, clean_chunk,
                                        in_tts_cooldown, in_conversation)

                # 5. Command buffer: add chunks while recording
                if self.cmd_buf.is_recording:
                    # Track that we heard real speech (for attention window:
                    # only close-on-silence if the user actually spoke).
                    if vad_state:
                        if self._speech_start_ts <= 0:
                            self._speech_start_ts = time.time()  # P0 guard anchor
                        self._heard_speech = True
                        # No recognized words alone cannot prove a stalled
                        # decoder. Advancing service acknowledgements keep a
                        # healthy wordless stream alive. Recover at the STREAM level only:
                        # cancel it and let the turn batch-retry when green.
                        # The pipeline NEVER stops/restarts the ASR service —
                        # it stays resident; a genuinely dead service is the
                        # out-of-band asr_watchdog's job.
                        if (_asr_live_on()
                                and not self._asr_timed_out
                                and not self.live_asr.last_partial
                                and self._speech_start_ts > 0
                                and time.time() - self._speech_start_ts > 5.0
                                and not getattr(self.live_asr, "has_recent_progress",
                                                lambda **_: False)(max_age_s=5.0)):
                            self._asr_timed_out = True
                            log_event("ASRTimeout", {
                                "speech_s": round(time.time() - self._speech_start_ts, 1),
                                "had_partial": False,
                                "had_recent_progress": False,
                            })
                            logger.error("[PIPELINE] ASR progress timeout (5s) — cancelling stream, batch-retry when green")
                            try:
                                self.live_asr.cancel()
                            except Exception:
                                pass
                    # The wake-word attention window is not needed in direct
                    # listening. Bound silence even if the VAD transition is lost.
                    if self.listen_all or getattr(self,"_caption_turn_token",None) or _assistant_sleeping():
                        if self.vad_gate.in_speech:
                            self._direct_silence_s = 0.0
                        else:
                            self._direct_silence_s = getattr(self,"_direct_silence_s",0.0) + len(clean_chunk)/16000.0
                        threshold = self._direct_endpoint_after()
                        if self._direct_silence_s >= threshold and not self.barge_in.is_playing:
                            logger.info("[PIPELINE] Direct silence endpoint %.2fs",self._direct_silence_s)
                            if self._heard_speech:
                                _trace_mark("vad_endpoint")
                                self._voice_diag_endpoint=(time.monotonic(),self._direct_silence_s*1000)
                                self.cmd_buf._stop_async()
                            else:
                                self.cmd_buf.cancel()
                                self.live_asr.cancel()
                                self.post_wake = False
                            continue
                    # ChatGPT-style backchannels: track user speech/pauses and
                    # drop short engagement acks ("mm-hmm") into their pauses.
                    chunk_dt = len(clean_chunk) / 16000.0
                    if _assistant_sleeping() or getattr(self,"_caption_turn_token",None):
                        pass  # neither sleep nor captions produce backchannels
                    elif vad_state:
                        self.backchannel.add_speech_time(chunk_dt)
                    else:
                        # User paused — maybe play an engagement ack.
                        # Registry-driven persona→voice (voices.yaml); default qiqi.
                        try:
                            from engines.voice.persona import voice_for as _pvf
                        except ImportError:
                            try:
                                from persona import voice_for as _pvf
                            except ImportError:
                                def _pvf(p):
                                    return {"moonlight": "qiqi", "mi": "mi",
                                            "zero_two": "zero_two"}.get(p, "qiqi")
                        bc_voice = _pvf(self.last_wake_persona or "moonlight")
                        self.backchannel.maybe_play(
                            bc_voice, vad_result.get("silence_duration", 0.0))

                    # While a backchannel ack plays, do NOT feed mic chunks into
                    # the command buffer — the ack's speaker echo would otherwise
                    # be transcribed by ASR as part of the user's command.
                    #
                    # Same rule while SHE is speaking (2026-10-17): with no
                    # aligned AEC reference unavailable, her TTS
                    # comes straight back through the mic, and the attention
                    # window (30s) kept the buffer open across her whole reply —
                    # the transcript came back as her own words spliced onto the
                    # user's ("…I'm here would you like to remember how is the
                    # time"). Interrupting still works: barge-in is detected on
                    # its own RMS path above and opens a FRESH buffer (main:1050).
                    if (not self.backchannel.is_muted()
                            and not self.barge_in.is_playing):
                        self.cmd_buf.add_chunk(clean_chunk)
                        # Live ASR: stream the same chunk so the transcript is
                        # ready the instant silence is detected (F5 streaming
                        # partials off → skipped; batch path transcribes later).
                        if _asr_live_on():
                            self._send_live_asr_chunk(clean_chunk)
                else:
                    # Not recording — keep the rolling pre-roll buffer fresh so
                    # speech spoken during/right-after the wake word is captured.
                    if not self.barge_in.is_playing and not in_tts_cooldown:
                        self._pre_roll.append(clean_chunk)
                    else:
                        self._pre_roll.clear()

            except Exception as e:
                logger.error(f"Pipeline error: {e}", exc_info=True)
                time.sleep(0.01)

    # ── MIC LAB tap helpers (2026-09-02) ─────────────────────────────
    def _apply_listen_all(self, listen_all: bool) -> None:
        """One owner for the wake-gated <-> listen-all transition.

        listen_all=True  = wake scoring bypassed entirely; sustained VAD
        speech opens a turn. Thresholds go to the never-fire sentinel so a
        stray model hit can't fight the bypass — safe only because scoring
        is skipped in that mode (_wake_and_clap returns early).
        listen_all=False = classic wake-gated; thresholds are restored to
        the MEASURED values (WAKE_TUNED), never the 0.3/0.3 that silently
        de-tuned them.
        """
        listen_all = bool(listen_all)
        CONFIG["listen_all"] = listen_all
        if not listen_all and not self.wake.models:
            self.wake.load_models()
        self.listen_all = listen_all
        # DICT in both directions: WakeWordDetector treats a non-dict
        # threshold as "use the built-in defaults" (0.5/0.7) — passing the
        # bare 1.0 scalar there would have made her MORE sensitive, the
        # opposite of the intent.
        thr = ({"moonlight": WAKE_NEVER, "zero_two": WAKE_NEVER}
               if listen_all else dict(WAKE_TUNED))
        CONFIG["wake"]["threshold"] = thr
        try:
            self.wake.threshold = dict(thr)
        except Exception:
            pass

    def _tap_maybe_trigger(self, vad_state, in_conversation,
                           clean_chunk, in_tts_cooldown):
        """Conversation-mode auto-trigger (extracted verbatim from the loop
        so /mic/record takes can bypass ALL wake triggers while tapping)."""
        if in_conversation and not self.post_wake and not self.barge_in.is_playing and not in_tts_cooldown:
            # Noise gate (same as listen-all): ambient noise in the 10s
            # post-TTS window used to auto-open empty follow-up turns.
            if (self._conv_speech_streak >= 8 and self.vad_gate.in_speech
                    and not self.cmd_buf.is_recording):
                logger.info(f"[PIPELINE] Conversation mode: sustained speech ({self._conv_speech_streak} chunks), starting recording")
                self._on_wake({"persona": self.last_wake_persona or "moonlight", "confidence": 0.5, "conversation": True})

    def _listen_all_speech_ready(self, clean_chunk, vad_state):
        """Idle listen-all gate: sustained speech above the ambient floor.

        Steady room noise reaches FireRed ``in_speech`` easily, so VAD
        onset alone is not evidence of a person talking. Require ~400 ms
        of consecutive VAD speech (5 x 80 ms chunks; the 800 ms pre-roll
        still seeds the turn, so the first word is not clipped) AND a peak
        chunk RMS above ``max(0.012, 1.8 * ambient_ema)``, where the EMA is
        tracked from non-speech chunks only. Wake-word mode, caption and
        sleep turns, the post-TTS conversation window, and the native
        barge-in gate are separate paths and unaffected.
        """
        if len(clean_chunk) == 0:
            return False
        rms = float(np.sqrt(np.mean(clean_chunk.astype(np.float32) ** 2))) / 32768.0
        if not vad_state:
            ema = getattr(self, "_ambient_rms_ema", 0.0)
            self._ambient_rms_ema = rms if ema <= 0 else 0.95 * ema + 0.05 * rms
            self._listen_peak_rms = 0.0
            return False
        peak = max(rms, getattr(self, "_listen_peak_rms", 0.0))
        self._listen_peak_rms = peak
        if not self.vad_gate.in_speech or self._conv_speech_streak < 5:
            return False
        floor = max(0.012, 1.8 * getattr(self, "_ambient_rms_ema", 0.0))
        return peak >= floor

    def _wake_and_clap(self, vad_state, clean_chunk, in_tts_cooldown,
                       in_conversation=None):
        """Normal wake-word + clap detection (extracted verbatim from the
        loop; skipped entirely while a Mic Lab take is being tapped).

        in_conversation was referenced here but never defined in this scope,
        so EVERY wake-word hit raised
            NameError: name 'in_conversation' is not defined
        at the listen-all _on_wake() call. The exception escaped into the
        capture loop, so a detected wake word never opened a turn: no
        recording, no ASR audio, no LLM, no TTS. Symptom was "the VAD bar
        blinks and fills but nothing is transcribed".
        Derived from the same source of truth as _loop when not passed in.
        """
        if in_conversation is None:
            in_conversation = (
                (time.time() - self._tts_stop_time) < self.conversation_window
                if self._tts_stop_time > 0 else False)
        # LISTEN-ALL bypass (2026-09-21, wake switch OFF): no wake scoring —
        # FireRed already requires a sustained onset before reporting speech.
        # Open on that transition so an extra 80 ms capture chunk cannot
        # suppress a short utterance.
        if getattr(self, "listen_all", False) or CAPTIONS.token() or _assistant_sleeping():
            # Idle listen-all (no caption session, not asleep) needs sustained
            # speech above the ambient floor — steady room noise must not open
            # a turn. Caption/sleep turns keep their immediate onset path.
            idle_listen_all = (bool(getattr(self, "listen_all", False))
                               and not CAPTIONS.token()
                               and not _assistant_sleeping())
            ready = (self._listen_all_speech_ready(clean_chunk, vad_state)
                     if idle_listen_all else
                     (self.vad_gate.in_speech and self._conv_speech_streak >= 1))
            if (not self.post_wake and not self.barge_in.is_playing
                    and not in_tts_cooldown and ready):
                self._conv_speech_streak = 0
                self._listen_peak_rms = 0.0
                self._on_wake({"persona": self.last_wake_persona or "moonlight",
                               "confidence": 1.0, "conversation": True})
            elif idle_listen_all and self._conv_speech_streak == 5:
                logger.info(
                    "[WAKE] idle listen-all gate held: peak_rms=%.4f ambient_ema=%.4f streak=%d",
                    getattr(self, "_listen_peak_rms", 0.0),
                    getattr(self, "_ambient_rms_ema", 0.0),
                    self._conv_speech_streak)
                return
            elif not idle_listen_all and self._conv_speech_streak == 2:
                # Diagnostic (2026-10-18): silent gate drops made "she
                # ignored me" invisible in logs. Fires once per utterance
                # (streak crosses 3 exactly once while the gate stays shut).
                logger.info(
                    "[WAKE] turn gate blocked: post_wake=%s playing=%s "
                    "tts_cooldown=%s in_speech=%s streak=%d",
                    self.post_wake, self.barge_in.is_playing,
                    in_tts_cooldown, self.vad_gate.in_speech,
                    self._conv_speech_streak)
            return  # FireRed + transcript decide; no audio-model trigger

        # Gated mode (wake switch ON): score every speech chunk. This is the
        # ONLY live feed to the FireRed gate — it used to sit inside the
        # `if listen_all:` block, i.e. after that block's `return`, so it
        # never ran in EITHER mode: chunks_seen stayed 0, the wake word could
        # not fire, and every in_speech consumer (F1 "hearing", the noise
        # gate) was blind. Fixed 2026-09-22 by dedenting to the method body.
        if self.wake.mode == "onnx" or vad_state:
            # OUTPUT MUTE (2026-10-17): the section-4 contract says wake
            # detection runs ONLY when TTS is not playing and the post-TTS
            # cooldown has passed — but only the listen-all and clap paths
            # honored that; gated-mode scoring ran through playback, so the
            # presence ack (raw sounddevice, never sets barge_in.is_playing)
            # and her own TTS re-fired the wake word. Every wake played another
            # ack / another reply: a self-sustaining storm (8 WakeDetected in
            # 40s, each opening a command buffer on her own voice).
            # armed=False keeps the gate + telemetry flowing (F1 "hearing"
            # stays live) while scoring nothing. The proper echo fix — feeding
            # playback reference is supplied by the exact-stream monitor;
            # the wake suppression remains essential during speech.
            armed = not (self.backchannel.is_muted()
                         or self.barge_in.is_playing
                         or in_tts_cooldown)
            persona = self.wake.check_wake(clean_chunk, armed=armed)
            if persona:
                self._on_wake({"persona": persona, "confidence": 0.5})

        # Clap activation (GOAL.md M): double-clap wakes Moonlight.
        # Runs on AEC-cleaned audio so TTS echo can't trigger it.
        # VAD acceptance (2026-09-01): claps are non-speech transients —
        # FireRed prob stays low on them. If the gate says speech (vocal
        # music, TV talk), the candidate is rejected. This kills the
        # music/speech false-trigger class the DSP tests alone missed.
        if not self.post_wake and not self.barge_in.is_playing and not in_tts_cooldown:
            if (self.wake.last_vad is not None and self.wake.last_vad.get("prob") is not None
                    and self.wake.last_vad.get("is_speech")):
                pass  # gate says speech → clap suppressed
            elif self.clap.process(clean_chunk):
                log_event("ClapWake", {"claps": self.clap.claps_required})
                self._on_wake({"persona": "moonlight", "confidence": 0.6, "clap": True})

    def _predictive_preload_voice(self, persona: str):
        """Record cache-only pre-turn intent. Cold work requires a speech lease."""
        from voice_loop import PERSONA_VOICES, request_voice_preload
        voice=PERSONA_VOICES.get(persona)
        if voice:request_voice_preload(voice)

    def _on_wake(self, data: dict):
        """Handle wake word detection."""
        persona = data.get("persona", "unknown")
        confidence = data.get("confidence", 0.0)
        with self._tts_state_lock:
            self._capture_generation += 1
            self.post_wake = True
        self.last_wake_persona = persona
        self._caption_turn_token=None if wake_lock.locked() else CAPTIONS.token()
        caption_turn=bool(self._caption_turn_token)
        # Drop the wake detector's rolling window: it still holds the audio
        # that triggered this turn (and the presence ack about to play),
        # which re-scored at 0.999 when the cooldown lapsed — the wake
        # storm. Every trigger path funnels through here (wake word, clap,
        # conversation, mic-lab tap), so one call covers them all.
        try:
            self.wake.flush()
        except Exception:
            pass
        asleep=_assistant_sleeping()
        self._last_wake_was_conversation = bool(data.get("conversation")) or asleep or caption_turn
        self._heard_speech = bool((self.listen_all or asleep or caption_turn) and data.get("conversation"))
        self._direct_silence_s = 0.0
        self._attention_lapsed = False
        self._speech_start_ts = 0.0     # P0: fresh per-utterance guard
        self._asr_timed_out = False
        log_event("WakeDetected", {"persona": persona, "confidence": confidence})

        # PERF FIX: start loading this persona's voice NOW (background), so the
        # VRAM voice-swap overlaps with ASR listening instead of blocking the reply.
        if not asleep and not caption_turn:
            self._predictive_preload_voice(persona)

        # Start command buffer with pre-roll (speech spoken during/right-after
        # the wake word is preserved instead of lost to the 2s detection window)
        pre = list(self._pre_roll)
        self.cmd_buf.start(pre_buffer=pre)
        self._pre_roll.clear()
        self.semantic_vad.reset()
        # Preserve the speech onset detected by FireRed in direct mode.
        if not (self.listen_all or asleep or caption_turn):
            self.vad.reset()
        self.backchannel.reset()  # fresh engagement-ack budget per utterance

        # Presence ack (2026-08-16): the user wants her to FEEL present the
        # instant the wake word lands — a short "mm-hmm"/"yeah" from pre-synth
        # WAVs (zero latency, no TTS round-trip). Only for a REAL wake word,
        # not speculative conversation-mode auto-triggers.
        self._presence_acked = False
        if not self._last_wake_was_conversation:
            bc_voice = {"moonlight": "qiqi", "zero_two": "zero_two", "mi": "mi"}.get(persona, "qiqi")
            try:
                self._presence_acked = self.backchannel.play_presence_ack(bc_voice)
            except Exception as e:
                logger.warning(f"[PIPELINE] presence ack failed: {e}")

        # Live ASR streaming (2026-08-16): start transcribing NOW, feeding the
        # pre-roll so speech spoken during the wake word is included. The final
        # transcript will be ready the instant silence is detected. F5
        # "ASR streaming partials" off → no live stream; the turn falls back
        # to batch transcription on silence.
        _trace_begin()
        _trace_mark("wake")
        if _asr_live_on():
            try:
                self._start_live_asr(pre)
            except Exception as e:
                logger.warning(f"[PIPELINE] live ASR start failed: {e}")

        # Play ack backchannel (disabled — causes unwanted beep before TTS)
        # self._play_ack(persona)

        # Attention window (2026-08-16): after the wake word she STAYS PRESENT
        # and keeps listening — the user may pause to think before speaking.
        # The old version killed the buffer after just 5s of silence, so if
        # Starlight said the wake word then paused >5s, she went deaf. Now the
        # buffer stays open up to 30s of continuous silence; any speech activity
        # extends the window, and normal VAD→silence→command flow handles the
        # actual utterance. If the window lapses with no speech, close quietly
        # (the presence ack already said "I'm here" — no second ack needed).
        def _no_speech_timeout():
            deadline = time.time() + 30.0  # 30s attention window
            while time.time() < deadline:
                time.sleep(2.0)
                if not (self.cmd_buf.is_recording and self.post_wake):
                    return  # already processed or cancelled
                # Extend ONLY on real detected speech. The old `recent_rms >= 0.06`
                # clause was dead code that never stopped: the room's ambient floor
                # is ~0.55 RMS (fan/TV), so it re-armed the deadline every tick and
                # every turn ballooned to the 30s max_duration → giant ASR blob →
                # empty transcript → 11s latency. Silence between sentences now
                # closes the buffer via normal VAD flow instead.
                if self.vad.is_speaking:
                    deadline = time.time() + 15.0  # extend: user is active
            # Window elapsed in continuous silence — close quietly.
            if self.cmd_buf.is_recording and self.post_wake:
                logger.info("[PIPELINE] Attention window elapsed (no speech), closing quietly")
                self._attention_lapsed = True  # presence ack already said "I'm here"
                self.cmd_buf.stop()

        import threading
        t = threading.Thread(target=_no_speech_timeout, daemon=True)
        t.start()

    def _direct_endpoint_after(self) -> float:
        """Bound a missed endpoint using the same transcript as semantic VAD.

        A missing partial is common on short turns. In that case honor the
        configured silence time instead of forcing the incomplete-sentence hold.
        """
        vad = self.vad
        threshold = float(getattr(vad, "silence_threshold", .9))
        semantic = getattr(vad, "semantic_vad", None)
        if (getattr(vad, "semantic_enabled", False) and semantic is not None
                and getattr(semantic, "current_transcript", "").strip()):
            threshold = (vad.semantic_min_silence if semantic.is_complete()
                         else vad.semantic_max_hold)
        return max(.2, min(2., threshold))

    def _smart_endpoint(self, fire_after: float) -> float:
        """P1 smart endpoint (ASR_SMART_ENDPOINT, default on).

        Delegates to service_asr.smart_endpoint_after with the live partial:
        transcript ending in . ? ! can fire after 250 ms of silence (never
        below 200 ms); otherwise the caller's threshold is returned unchanged.
        """
        try:
            from service_asr import smart_endpoint_after
        except Exception:
            return fire_after
        partial = (self.live_asr.last_partial or "") if _asr_live_on() else ""
        return smart_endpoint_after(partial, fire_after)

    def _on_silence(self, data: dict):
        """Handle silence detected (VAD + Semantic VAD)."""
        log_event("SilenceDetected", data)
        if self.cmd_buf.is_recording:
            # Attention window (2026-08-16): if the user hasn't actually spoken
            # yet (just said the wake word and is pausing to think), do NOT
            # close the buffer on this silence — keep listening. The 30s
            # attention-window timer is the only thing allowed to close a
            # no-speech buffer. This fixes "she stops listening a few seconds
            # after the wake word".
            if not self._heard_speech:
                logger.info("[PIPELINE] Silence before any speech — keeping attention window open")
                return
            _trace_mark("vad_endpoint")
            silence=diagnostic_number(data.get("duration"))
            self._voice_diag_endpoint=(time.monotonic(),silence*1000 if silence is not None else None)
            self.cmd_buf._stop_async()
            # post_wake reset is owned by _on_command_ready (all paths: verified
            # → voice-loop finally; rejected/too-short → immediate). Do NOT reset
            # here — doing so re-armed wake detection while the voice loop was
            # still running ASR→intent→TTS, letting the user's own speech tail
            # trigger a PHANTOM re-wake → stray fallback ack. (2026-08-16)
        else:
            # VAD keeps running during reasoning. A silent endpoint with no
            # recording must not release the current turn's ownership.
            with self._tts_state_lock:
                if self._tts_lease is None and not self.barge_in.is_playing:
                    self.post_wake = False
    def publish_stt_final(self, text: str, ms=None, source="live"):
        if (text and text.strip() and not wake_lock.locked()
                and (voice_controls.parse(text) or {}).get("action") != "wake_lock"):
            log_event("STTFinal", {"transcript":text.strip()[:4096],
                                   "asr_ms":ms,"source":source})

    def _on_command_ready(self, data: dict):
        """Handle command buffer complete → verify → ASR → LLM → TTS."""
        lock_generation=wake_lock.controller().generation
        if wake_lock.controller().bypass_asr:
            return
        audio = data["audio"]
        duration = data["duration"]
        log_event("CommandReady", {"duration": duration, "samples": len(audio)})
        ready=time.monotonic()
        with self._tts_state_lock:
            capture_generation=self._capture_generation
            live_stream=self._live_asr_for_capture(capture_generation)
            capture_retried=bool(self._asr_timed_out)
            trace_key=_trace_key()
        caption_token=getattr(self,"_caption_turn_token",None)
        if caption_token and caption_token!=CAPTIONS.token():
            (live_stream.cancel() if live_stream is not None else None)
            self.post_wake=False
            return
        latched=getattr(self,"_voice_diag_endpoint",None)
        self._voice_diag_endpoint=None
        endpoint_ms=(latched[1] if latched and 0 <= ready-latched[0] < 1.0 else None)
        def note(outcome,*,source=None,stages=None,retried=False):
            VOICE_DIAGNOSTICS.record(outcome,capture_ms=duration*1000,endpoint_ms=endpoint_ms,
                source=source,stages=stages,since_ready_ms=(time.monotonic()-ready)*1000,retried=retried)


        # Skip if audio is too short (likely no-speech timeout, just noise)
        if duration < (0.32 if self.listen_all or caption_token or _assistant_sleeping() else 1.0):
            logger.info(f"[PIPELINE] Audio too short ({duration:.1f}s), skipping")
            note("too_short")
            (live_stream.cancel() if live_stream is not None else None)  # abandon any in-flight live stream
            self.post_wake = False
            return

        # Quiet-audio short-circuit (2026-08-16): a false wake followed by pure
        # silence produces a long buffer of near-ambient RMS. Transcribing it is
        # wasted work — detect it here and skip the voice loop entirely. The
        # fallback-ack logic below still answers a REAL wake with a short ack.
        #
        # CRITICAL GUARD (2026-08-16, phone-audio bug): if live ASR already
        # produced ANY partial transcript, real speech is present — NEVER drop
        # it. Phone/speaker audio is quieter than direct voice and was being
        # killed by the energy threshold even though ASR heard it fine.
        # The energy check is now a LAST-RESORT filter for truly silent buffers.
        live_partial = ((self.live_asr.last_partial or "").strip()
                        if _asr_live_on() else "")
        if live_partial or ((self.listen_all or caption_token or _assistant_sleeping()) and self._heard_speech):
            if not _assistant_sleeping():
                logger.info("[PIPELINE] Live ASR/VAD heard speech, transcribing")
        else:
            # Robust detector: count 100ms windows whose RMS exceeds the speech
            # threshold. Real speech produces MANY consecutive above-threshold
            # windows; ambient noise only produces isolated spikes. Require at
            # least 3 above-threshold windows (>=0.3s of genuine speech energy).
            # 2026-09-01: 0.04 → 0.02 — measured ambient now runs rms ~0.002-0.008
            # (quiet room, mic gain 56%), so far/normal-distance speech at
            # ~0.02-0.04 was being rejected as "quiet audio" after a clap wake.
            # 0.02 is still ~3x above ambient p90 — spikes stay rejected.
            speech_windows = 0
            if len(audio):
                audio_f = audio.astype(np.float32) / 32768.0
                win = 1600  # 100ms at 16kHz
                n_win = max(1, len(audio_f) // win)
                wins = audio_f[: n_win * win].reshape(n_win, win)
                win_rms = np.sqrt(np.mean(wins ** 2, axis=1))
                speech_windows = int((win_rms > 0.02).sum())
            if speech_windows < 3:
                logger.info(f"[PIPELINE] Quiet audio ({speech_windows} speech-windows < 3), skipping transcription")
                note("quiet")
                (live_stream.cancel() if live_stream is not None else None)
                # Real wake (not a speculative conversation auto-trigger) → ack.
                # BUT if the presence ack already played at wake (or the attention
                # window lapsed), don't speak a SECOND ack — she already said
                # "I'm here". Avoids double-ack on a silent wake.
                if not self._last_wake_was_conversation and not self._presence_acked and not self._attention_lapsed:
                    self._speak_fallback_ack()
                self.post_wake = False
                return

        if self.verifier.enabled and not caption_token:
            check = self.verifier.verify(audio[:8 * 16000], wake_confidence=0.5)
            if not check["verified"] and duration <= 2.5:
                log_event("SpeakerRejected", {"score": check["score"]})
                note("speaker_rejected")
                self._play_not_verified()
                (live_stream.cancel() if live_stream is not None else None)
                self.post_wake = False
                return
        log_event("VoiceLoopStart", {"persona": self.last_wake_persona, "audio_duration": duration})

        # Run the full voice loop in a background thread (non-blocking)
        import threading
        def _run_loop():
            try:
                # Live ASR (2026-08-16): finish the stream HERE (background
                # thread) — never in the audio loop, or mic capture stalls.
                # Near-instant when the server already computed partials.
                live_transcript = ""
                _live_on = live_stream is not None
                _retried=capture_retried
                if _retried:
                    # P0 (Phase 8): the live stream produced no partial and
                    # was cancelled; the ASR service itself is untouched
                    # and stays resident. Green is a no-op while healthy;
                    # a truly dead service is healed out-of-band by
                    # asr_watchdog. The voice loop then batch-retries the
                    # full buffered audio (pre_transcript="" forces the
                    # batch transcribe path).
                    from asr_watchdog import wait_asr_green
                    log_event("ASRRetry", {"waiting_for_green": True})
                    if wait_asr_green(timeout=3.0):
                        logger.info("[PIPELINE] ASR green — batch-retrying turn")
                    else:
                        logger.warning("[PIPELINE] ASR not ready for batch fallback; released turn")
                        note("asr_backend_unavailable",retried=True)
                        return
                elif _live_on:
                    try:
                        t_fin = time.time()
                        live_transcript = live_stream.finish(timeout=6.0)
                        if caption_token:
                            logger.info("[PIPELINE] caption ASR completed in %.3fs, text=%s",
                                        time.time()-t_fin,bool(live_transcript.strip()))
                        elif not _assistant_sleeping():
                            logger.info("[PIPELINE] live ASR final in %.3fs (%d chars)",time.time()-t_fin,len(live_transcript))
                    except Exception as e:
                        logger.warning(f"[PIPELINE] live ASR finish failed: {e}")
                else:
                    # F5 streaming partials off — no live stream was
                    # opened; the voice loop batch-transcribes the audio.
                    logger.info("[PIPELINE] asr_streaming off — batch transcribe")

                from voice_loop import VoiceLoop
                if lock_generation != wake_lock.controller().generation or wake_lock.controller().bypass_asr:
                    return
                if caption_token or (not CONFIG.get("voice_loop", True) and not _assistant_sleeping()):
                    # F5 switch: assistant off — wake/ASR still work,
                    # but she does not think or speak.
                    if not live_transcript.strip():
                        from voice_loop import ASRBackendUnavailable, transcribe_audio
                        t_asr = time.monotonic()
                        try:
                            live_transcript = transcribe_audio(audio,fail_loud=True) or ""
                        except ASRBackendUnavailable:
                            note("asr_backend_unavailable",source="batch_retry" if _live_on else "batch",
                                 stages={"asr_ms":(time.monotonic()-t_asr)*1000},retried=_retried)
                            return
                        stt_ms=(time.monotonic()-t_asr)*1000
                        source="batch_retry" if _live_on or _retried else "batch"
                        if capture_generation==self._capture_generation and (not caption_token or CAPTIONS.token()==caption_token):
                            self.publish_stt_final(live_transcript,stt_ms,"caption" if caption_token else "batch")
                    else:
                        source="streaming"
                        finish_s=live_stream.finish_latency_s
                        stt_ms=finish_s*1000 if finish_s is not None else None
                        if capture_generation==self._capture_generation and (not caption_token or CAPTIONS.token()==caption_token):
                            self.publish_stt_final(live_transcript,stt_ms,"caption" if caption_token else "live")
                    note("stt_only" if live_transcript.strip() else "asr_empty",source=source,
                         stages={"asr_ms":stt_ms},retried=_retried)
                    if not caption_token:
                        log_event("VoiceLoopOff", {"transcript": live_transcript[:80]})
                    return
                with self._tts_state_lock:
                    if capture_generation!=self._capture_generation:return
                loop = VoiceLoop()
                # Real ASR stage latency (silence → final) measured by the
                # live stream — attribute it to the turn so PERF is honest.
                _asr_ms = None
                if _live_on and live_transcript.strip() and not _retried and live_stream.finish_latency_s is not None:
                    _asr_ms = live_stream.finish_latency_s * 1000
                result = loop.process_command(
                    audio, self.last_wake_persona or "moonlight",
                    pipeline=self,
                    pre_transcript=live_transcript,
                    pre_asr_ms=_asr_ms,
                    speak=bool(CONFIG.get("voice_loop",True)),
                    # follow-up inside the post-TTS conversation window:
                    # the user answers her without repeating her name,
                    # so the transcript wake gate must not fire
                    conversation=bool(self._last_wake_was_conversation),
                    trace_key=trace_key,
                )
                with self._tts_state_lock:
                    if capture_generation!=self._capture_generation:
                        result["aborted"]=True
                # Guaranteed answer (2026-08-16): after a REAL wake word,
                # never leave Starlight in silence. If ASR heard nothing
                # usable, speak a short in-persona ack. (Conversation-mode
                # auto-triggers stay silent — those are speculative.)
                # Skip if the presence ack already played at wake — she
                # already said "I'm here", a second ack is redundant.
                if result.get("sleep_ignored"):
                    log_event("SleepGate",{"ignored":True})
                    return
                if (not _assistant_sleeping()
                        and not result.get("response")
                        and not result.get("self_echo")
                        and not result.get("aborted")
                        and not result.get("error")
                        and not self._last_wake_was_conversation
                        and not self._presence_acked
                        and not self._attention_lapsed
                        and not result.get("wake_miss")):
                    ack = self._speak_fallback_ack()
                    if ack:
                        result["response"] = ack
                        result["fallback_ack"] = True
                stages=result.get("stage_ms",{})
                source=("streaming" if live_transcript else "batch_retry" if _retried or _live_on else "batch")
                outcome=("asr_backend_unavailable" if result.get("asr_backend_unavailable") else
                         "error" if result.get("error") else "wake_miss" if result.get("wake_miss")
                         else "interrupted" if result.get("aborted") else "self_echo" if result.get("self_echo")
                         else "asr_empty" if not result.get("transcript") else "complete")
                note(outcome,source=source,stages=stages,retried=_retried)
                if result.get("wake_miss"):
                    log_event("WakeMiss", {"transcript": result.get("transcript", "")[:80]})
                log_event("VoiceLoopComplete", {
                    "transcript": result.get("transcript", "")[:300],
                    "response": result.get("response", "")[:600],
                    "latency": result.get("total_latency", 0),
                    "stage_ms": result.get("stage_ms", {}),
                    # barge-in truth (voice_loop result) — the F2 chat
                    # renders ⏹ interrupted off this; absent on old
                    # engines, which reads as False.
                    "aborted": bool(result.get("aborted", False)),
                    "error": result.get("error"),
                })
            except Exception as e:
                note("error")
                logger.error(f"Voice loop failed: {e}", exc_info=True)
                log_event("VoiceLoopError", {"error": str(e)})
            finally:
                # Re-arm wake detection only AFTER the full turn completes.
                # (Keeps wake gated during ASR→intent→TTS so the user's own
                # speech tail / TTS echo can't trigger a phantom re-wake.)
                try:
                    _trace_end(turn_key=trace_key)
                except Exception:
                    pass
                with self._tts_state_lock:
                    if capture_generation==self._capture_generation:
                        self.post_wake = False

        t = threading.Thread(target=_run_loop, daemon=True)
        t.start()
        # NOTE: post_wake stays True until _run_loop finishes (VoiceLoopComplete).
        # Resetting it here (the old behavior) re-armed wake detection during
        # the ~1s ASR→intent→TTS window, so the tail of the user's own speech
        # (or TTS echo) triggered a PHANTOM second wake → empty VoiceLoop →
        # stray fallback ack on top of the real answer. (2026-08-16)

    def _reset_quiet_interrupt(self):
        with self._tts_state_lock:
            lease=self._tts_lease
            if lease is not None:
                lease.native_gate.reset()
                lease.quiet_gate.reset()

    def _quiet_phase_allowed(self,lease):
        return bool(lease is not None and not lease.cancelled.is_set()
                    and (not lease.audio_possible.is_set()
                         or lease.quiet_after_audio(time.monotonic())))

    def _native_interrupt_allowed(self,lease):
        return bool(lease is not None and not lease.cancelled.is_set()
                    and lease.audio_possible.is_set() and lease.listen
                    and self.capture.native_aec_active()
                    and self.barge_in.enabled and not CONFIG.get("mic_muted")
                    and CONFIG["vad"].get("enabled",True) and not CAPTIONS.token()
                    and not self.cmd_buf.is_recording and not self.backchannel.is_muted()
                    and getattr(self,"_tap_chunks",None) is None and not _assistant_sleeping())

    def _check_native_interrupt(self,chunk,vad_state,rms):
        with self._tts_state_lock:
            lease=self._tts_lease
            if lease is None:return False
            if not self._native_interrupt_allowed(lease):
                lease.native_gate.reset()
                return False
            pre=lease.native_gate.feed(chunk,bool(vad_state),rms)
        if pre is None:return False
        return self._on_barge_in({"phase":"native_audio","timestamp":time.time()},
                                 expected_native_lease=lease,pre_buffer=pre)

    def _check_quiet_interrupt(self,chunk,vad_state):
        with self._tts_state_lock:
            lease=self._tts_lease
            if not self._quiet_phase_allowed(lease):
                if lease is not None:lease.quiet_gate.reset()
                return False
            if (not lease.listen or not self.barge_in.enabled or CONFIG.get("mic_muted")
                    or not CONFIG["vad"].get("enabled",True) or CAPTIONS.token()
                    or self.cmd_buf.is_recording or self.backchannel.is_muted()
                    or getattr(self,"_tap_chunks",None) is not None or _assistant_sleeping()):
                lease.quiet_gate.reset()
                return False
            pre=lease.quiet_gate.feed(chunk,bool(vad_state))
        if pre is None:return False
        # Revalidate ownership in the handoff: a TTS worker might have
        # submitted audio or a new turn might have claimed the latch.
        phase="quiet_gap" if lease.audio_possible.is_set() else "thinking"
        return self._on_barge_in({"phase":phase,"timestamp":time.time()},
                                 expected_quiet_lease=lease,pre_buffer=pre)

    def _on_barge_in(self, event: dict, *, expected_quiet_lease=None, expected_native_lease=None, pre_buffer=None):
        """Handle user interruption during TTS.

        ChatGPT Advanced Voice behavior: when the user starts speaking while she
        is talking, she cuts her own speech and IMMEDIATELY starts listening to
        the user — no re-wake needed. The user's interrupted-utterance audio is
        captured via the pre-roll + fresh command buffer.
        """
        # Cancel the locally owned turn immediately, then stop only its
        # remote audio. Never let a delayed global stop cut a newer reply.
        with self._tts_state_lock:
            lease=self._tts_lease
            stop_endpoint=self.tts_playback_endpoint()
            if expected_quiet_lease is not None:
                if (lease is not expected_quiet_lease or not self._quiet_phase_allowed(lease)
                        or not lease.listen
                        or CONFIG.get("mic_muted") or CAPTIONS.token()
                        or not self.barge_in.enabled or not CONFIG["vad"].get("enabled",True)
                        or self.cmd_buf.is_recording or self.backchannel.is_muted()
                        or getattr(self,"_tap_chunks",None) is not None or _assistant_sleeping()):
                    return False
                self._quiet_interrupts=getattr(self,"_quiet_interrupts",0)+1
            if expected_native_lease is not None:
                if lease is not expected_native_lease or not self._native_interrupt_allowed(lease):
                    return False
                self._native_interrupts=getattr(self,"_native_interrupts",0)+1
            if lease:
                lease.cancelled.set()
                self.set_tts_playing(False)
            self._capture_generation += 1
            self._tts_stop_time = time.time()
            self.post_wake = True
        log_event("UserInterrupted",event)
        if lease:
            def cut():
                from voice_loop import tts_cancel_playback
                tts_cancel_playback(lease.turn_id, timeout=1.0, endpoint=stop_endpoint)
            threading.Thread(target=cut,name="barge-in-stop",daemon=True).start()
        else:
            # Legacy/ungated speech: keep the synchronous stop ordering.
            try:
                import requests
                requests.post(f"{stop_endpoint}/stop", timeout=2)
            except Exception:
                pass

        self._last_wake_was_conversation = True
        # Per-utterance ASR guards MUST be re-armed here exactly as _on_wake
        # does (main:951-954). Barge-in opens a NEW turn without going through
        # _on_wake, so until 2026-10-18 the new turn inherited the PREVIOUS
        # turn's _speech_start_ts (seen live: 13.0s old) and _heard_speech=True.
        # The ASR liveness guard then saw "13s of speech, no partial yet" one
        # second after the interrupt, declared the stream dead, restarted
        # starlight-asr.service mid-turn, and the batch retry came back
        # "Connection refused" → empty transcript → WakeMiss. Symptom:
        # interrupting her killed the reply AND the next transcription.
        self._heard_speech = True
        self._direct_silence_s = 0.0
        self._attention_lapsed = False
        self._speech_start_ts = time.time()
        self._asr_timed_out = False
        # Fresh command buffer seeded with pre-roll (captures the user's
        # interrupting speech that started before/during the cut).
        pre = list(self._pre_roll) if pre_buffer is None else pre_buffer
        self.cmd_buf.start(pre_buffer=pre)
        self._pre_roll.clear()
        self.semantic_vad.reset()
        if not self.listen_all:
            self.vad.reset()
        self.backchannel.reset()
        # Live ASR streaming (2026-08-16): transcribe the interrupting speech
        # live so the final transcript is ready the instant they pause. F5
        # "ASR streaming partials" off → batch path on silence instead.
        _trace_begin()
        _trace_mark("wake")
        if _asr_live_on():
            try:
                self._start_live_asr(pre)
            except Exception as e:
                logger.warning(f"[PIPELINE] live ASR start failed (barge-in): {e}")
        logger.info("[PIPELINE] Barge-in: cut TTS, now listening to user")
        return True

    def _play_ack(self, persona: str):
        """Play a random backchannel ack."""
        import random
        import glob
        ack_dir = os.path.expanduser("~/.hermes/moonlight-tts/backchannels")
        wavs = glob.glob(os.path.join(ack_dir, "*.wav"))
        if wavs:
            ack = random.choice(wavs)
            try:
                import soundfile as sf
                import sounddevice as sd
                audio, sr = sf.read(ack)
                sd.play(audio, sr, blocking=False)
                logger.info(f"[PIPELINE] Playing ack: {os.path.basename(ack)}")
            except Exception as e:
                logger.warning(f"[PIPELINE] Ack play failed: {e}")

    def _play_not_verified(self):
        """Play a short rejection sound when speaker verification fails."""
        if _assistant_sleeping():return
        try:
            import sounddevice as sd
            # Short low beep: 220Hz, 200ms
            sr = 22050
            t = np.arange(int(sr * 0.2)) / sr
            beep = (np.sin(2 * np.pi * 220 * t) * 0.3 * 32768).astype(np.int16)
            sd.play(beep, sr, blocking=True)
            logger.info("[PIPELINE] Played not-verified beep")
        except Exception as e:
            logger.warning(f"[PIPELINE] Not-verified beep failed: {e}")

    def claim_tts_playback(self, turn_id, listen=True, *, endpoint=None):
        """Give a spoken reply exclusive ownership of the local latch."""
        with self._tts_state_lock:
            target=(endpoint or _selected_tts_base()).rstrip("/")
            lease=SpeechLease(turn_id,listen=listen,endpoint=target)
            self.set_tts_playing(True,listen=listen,endpoint=target)
            self._tts_playing_since=time.time()
            self._tts_lease=lease
            return lease

    def mark_tts_submitted(self,lease):
        """Fence first audio submission against a quiet-phase interrupt."""
        with self._tts_state_lock:
            if self._tts_lease is not lease or lease.cancelled.is_set():return False
            lease.quiet_gate.reset()
            lease.submission_epoch+=1
            lease.submission_pending=True
            lease.playback_observed_at=0.0
            lease.playback_idle_since=0.0
            if not lease.audio_possible.is_set():
                lease.native_gate.reset()
                # Managed speech uses VAD with native AEC or verified silence,
                # not the legacy RMS-only detector.
                lease.audio_possible.set()
            return True

    def finish_tts_submission(self,lease,result):
        """Only an acknowledged enqueue can be followed by an idle probe."""
        with self._tts_state_lock:
            if self._tts_lease is not lease or lease.cancelled.is_set():return False
            if isinstance(result,dict) and result.get("played") is True:
                lease.submission_pending=False
            return True

    def observe_tts_playback(self,lease):
        """Called on the speech watcher, NEVER the capture/LLM thread."""
        with self._tts_state_lock:
            if (self._tts_lease is not lease or lease.cancelled.is_set()
                    or not lease.audio_possible.is_set() or lease.submission_pending):
                return
            epoch=lease.submission_epoch
            endpoint=lease.endpoint
        try:
            with urllib.request.urlopen(endpoint+"/playing",timeout=.25) as response:
                state=json.loads(response.read())
            idle=(state.get("playing") is False and state.get("busy") is False
                  and state.get("pending_segments")==0 and state.get("waiting_gap") is False)
        except Exception:idle=False
        with self._tts_state_lock:
            if (self._tts_lease is not lease or lease.cancelled.is_set()
                    or lease.submission_epoch!=epoch or lease.submission_pending):
                return
            now=time.monotonic()
            if not idle:
                lease.playback_idle_since=0.0
                lease.quiet_gate.reset()
            elif (not lease.playback_idle_since
                    or now-lease.playback_observed_at>.8):
                lease.playback_idle_since=now
                lease.quiet_gate.reset()
            lease.playback_observed_at=now

    def speech_turn_status(self):
        with self._tts_state_lock:
            lease=self._tts_lease
            phase=(("quiet_gap" if lease.quiet_after_audio(time.monotonic()) else "audio_possible")
                   if lease.audio_possible.is_set() else "thinking"
                   ) if lease is not None else ("legacy_audio" if self.barge_in.is_playing else "idle")
            return {"phase":phase,"turn_id":lease.turn_id if lease else None,
                    "interruptible":bool(lease and lease.listen and self.barge_in.enabled),
                    "quiet_interrupts":getattr(self,"_quiet_interrupts",0),
                    "native_interrupts":getattr(self,"_native_interrupts",0)}

    def release_tts_playback(self, lease):
        with self._tts_state_lock:
            if self._tts_lease is not lease:return False
            self._tts_lease=None
            self.set_tts_playing(False)
            if lease.playback_complete.is_set():
                self._active_tts_cooldown=.50
            return True

    def tts_playback_endpoint(self):
        """Endpoint owning the current acoustic latch, not the next selection."""
        with self._tts_state_lock:
            lease=self._tts_lease
            return (getattr(lease,"endpoint",None) or getattr(self,"_tts_endpoint",None)
                    or _selected_tts_base())

    def set_tts_playing(self, playing: bool, listen: bool = True, *, endpoint=None):
        """Tell pipeline TTS is playing (for barge-in + AEC reference).

        listen=False → text-chat turn: keep wake suppressed while she speaks,
        but disarm the interrupt trigger (user is typing, not talking).
        """
        with self._tts_state_lock:
            prior=self._tts_lease
            self._tts_lease=None
            if prior:prior.cancelled.set()
            if playing:
                self._tts_endpoint=(endpoint or _selected_tts_base()).rstrip("/")
                self._tts_playing_since = time.time()
                if not self.barge_in.is_playing:
                    _tts_playing_watchdog()
                # Cancel any in-progress command recording — TTS echo would be captured
                if self.cmd_buf.is_recording:
                    logger.info("[PIPELINE] TTS started, cancelling command buffer (echo prevention)")
                    self.cmd_buf.cancel()
                    # Also abort the live ASR stream for that abandoned utterance
                    try:
                        self.live_asr.cancel()
                    except Exception:
                        pass
                # NOTE (2026-08-16): do NOT reset post_wake here. The old reset
                # re-armed wake detection during the 1.0s barge-in arm delay, so the
                # tail of the user's own speech triggered a PHANTOM re-wake → empty
                # VoiceLoop → stray fallback ack on top of the real answer.
                # post_wake now stays True until the voice loop's finally block
                # resets it after VoiceLoopComplete.
            else:
                self._tts_endpoint=None
                self._active_tts_cooldown=getattr(self,"tts_cooldown",2.0)
                self._tts_playing_since = 0.0
                if self.barge_in.is_playing:
                    self._tts_stop_time = time.time()  # track when TTS stopped for cooldown
            self.barge_in.set_playing(playing, listen=listen)

    def feed_tts_reference(self, tts_chunk: np.ndarray):
        """Feed TTS audio to AEC as echo reference."""
        self.aec.set_reference(tts_chunk)

    def update_transcript(self, partial: str):
        """Feed ASR partial transcript to Semantic VAD."""
        self.semantic_vad.update_transcript(partial)

    def _live_asr_for_capture(self, generation=None):
        """Only a successfully started stream can supply the current final."""
        with self._tts_state_lock:
            current=self._capture_generation
            marker=getattr(self,"_live_asr_capture",None)
            if generation is None:generation=current
            if marker and marker[0]==generation==current:return marker[1]
            return None

    def _send_live_asr_chunk(self, chunk):
        with self._tts_state_lock:
            stream=self._live_asr_for_capture()
            if stream is not None:stream.send_chunk(chunk)

    def _start_live_asr(self, pre_roll=()) -> bool:
        """Apply saved ASR selection only when the prior capture has released it."""
        from live_asr import next_start
        with self._asr_switch_lock:
            with self._tts_state_lock:
                capture_generation = self._capture_generation
                self._live_asr_capture = None
            candidate, started = next_start(self.live_asr, on_partial=self._on_asr_partial)
            if not started:
                return False
            with self._tts_state_lock:
                if capture_generation != self._capture_generation:
                    candidate.cancel()
                    return False
                self.live_asr = candidate
                self._private_asr = wake_lock.locked()
                self._live_asr_capture = (capture_generation, candidate)
                confirm=getattr(candidate,"accept_confirmed_capture",None)
                if callable(confirm) and (self.listen_all or getattr(self,"_caption_turn_token",None) or _assistant_sleeping()):
                    confirm()
                for chunk in pre_roll:
                    candidate.send_chunk(chunk)
            return True

    def _on_asr_partial(self, partial: str):
        """Live ASR partial arrived (2026-08-16) — feed semantic VAD + log."""
        try:
            self.semantic_vad.update_transcript(partial)
            if not _assistant_sleeping():
                logger.debug("[PIPELINE] live ASR partial (%d chars)",len(partial))
        except Exception:
            pass

    def _speak_fallback_ack(self) -> str:
        """Speak a short ack and report it only after confirmed playback."""
        if _assistant_sleeping() or wake_lock.speech_blocked():
            return ""
        import random as _rnd
        try:
            speech_endpoint = _selected_tts_base()
            from voice_loop import tts_speak_direct, PERSONA_VOICES
            persona = self.last_wake_persona or "moonlight"
            acks = {
                "moonlight": ["Yes, Starlight?", "I'm here.", "Haan? I'm listening."],
                "zero_two": ["Darling~?", "Yes, my darling?", "I'm here, darling~"],
            }
            ack = delivery.wake_reply(persona) or _rnd.choice(acks.get(persona, acks["moonlight"]))
            persona = delivery.voice_base(persona)
            receipt = tts_speak_direct(
                ack, PERSONA_VOICES.get(persona, "qiqi"), pipeline=self,
                timeout=15, endpoint=speech_endpoint)
            if not receipt.get("playback_complete"):
                logger.warning("[PIPELINE] fallback ack playback was not confirmed")
                return ""
            logger.info(f"[PIPELINE] fallback ack: '{ack}'")
            return ack
        except Exception as ack_err:
            logger.warning(f"[PIPELINE] fallback ack failed: {ack_err}")
            return ""

    def _sysmon_speak(self, text: str, key: str = "") -> bool:
        """Voice a monitor alert only after explicit unqueued idle is observed."""
        if wake_lock.locked() or wake_lock.speech_blocked() or _assistant_sleeping():
            logger.info("[SYSMON] speech suppressed by wake lock or disabled TTS; not queued")
            return False
        try:
            speech_endpoint = _selected_tts_base()
            if self.post_wake or self.barge_in.is_playing or self.cmd_buf.is_recording:
                logger.info(f"[SYSMON] busy — alert held: {text[:60]}")
                return False
            now = time.time()
            if key and now - self._sysmon_spoke.get(key, 0.0) < SYSMON_SPEAK_COOLDOWN_S:
                return False
            try:
                with urllib.request.urlopen(f"{speech_endpoint}/playing", timeout=2) as response:
                    playback = json.loads(response.read())
                if (not isinstance(playback, dict) or playback.get("playing") is not False
                        or playback.get("busy") or playback.get("pending_segments")
                        or playback.get("waiting_gap")):
                    logger.info("[SYSMON] playback not explicitly idle — alert held")
                    return False
            except Exception:
                logger.info("[SYSMON] playback state unavailable — alert held")
                return False

            def still_idle():
                with self._tts_state_lock:
                    return (not self.post_wake and not self.barge_in.is_playing
                            and not self.cmd_buf.is_recording
                            and not (key and time.time() - self._sysmon_spoke.get(key, 0.0)
                                     < SYSMON_SPEAK_COOLDOWN_S))

            from voice_loop import tts_speak_direct, PERSONA_VOICES
            persona = self.last_wake_persona or "moonlight"
            receipt = tts_speak_direct(
                text, PERSONA_VOICES.get(persona, "qiqi"), pipeline=self,
                timeout=15, endpoint=speech_endpoint, can_start=still_idle)
            if not receipt.get("playback_complete"):
                logger.info("[SYSMON] alert playback was not confirmed")
                return False
            if key:
                self._sysmon_spoke[key] = time.time()
            log_event("SysmonAlert", {"text": text[:120], "key": key})
            return True
        except Exception as exc:
            logger.warning(f"[SYSMON] speak failed: {exc}")
            return False

    def stop(self):
        """Stop the pipeline."""
        self.running = False
        if hasattr(self,"_resource_stop"):
            self._resource_stop.set()
        from desktop.observer import stop as stop_desktop_observer
        stop_desktop_observer()
        try:
            from desktop.notifications import stop_monitor
            stop_monitor()
        except Exception:
            pass
        try:
            from desktop.alarms import stop_scheduler
            stop_scheduler()
        except Exception:
            pass
        reference=getattr(self,"_reference_capture",None)
        if reference is not None:reference.stop()
        self.capture.stop()
        if self._thread:
            self._thread.join(timeout=3)
        logger.info("=== Pipeline stopped ===")

    def stats(self) -> dict:
        # Worker delegation: which Pocket worker voice is speaking right now
        # (set by voice_loop when a [voice: worker] line is being synthesized).
        try:
            from voice_loop import WORKER_SPEAKING
        except ImportError:
            WORKER_SPEAKING = None
        activity = _activity_snapshot()
        resources = self._tui4_stats()
        admission = self._gpu_admission_status()
        from runtime_telemetry import stamp
        semantic, live = voice_controls.public_audio_stats(
            self.semantic_vad.stats(), self.live_asr.stats(),
            private=getattr(self, "_private_asr", False))
        power = power_modes.manager().telemetry()
        wake_state = wake_lock.controller().status()
        canvas_state = voice_controls.canvas_state()
        autopilot_state = voice_controls.autopilot_state()
        return {
            "capture": self.capture.stats(),
            "aec": ({**self.aec.stats(),"mode":"pipewire-webrtc","native_route":True,
                     "reference_state":"native_route"}
                    if self.capture.native_aec_active() else self.aec.stats()),
            "playback_reference": (self._reference_capture.stats()
                                   if getattr(self,"_reference_capture",None) else {"state":"not_started"}),
            "vad": self.vad.stats(),
            "wake": self.wake.stats(),
            "command_buffer": self.cmd_buf.stats(),
            "semantic_vad": semantic,
            "live_asr": live,
            "power": {**power,
                      "power_mode": power.get("requested_mode"),
                      "persona":delivery.session_preset() or "default",
                      "wake_lock":wake_state,
                      "canvas":canvas_state,
                      "autopilot":autopilot_state},
            "stt_session": {**CAPTIONS.status(),
                            "caption_turn": bool(self.post_wake and CAPTIONS.token() and CAPTIONS.token()==getattr(self,"_caption_turn_token",None)),
                            "waiting": bool(CAPTIONS.token() and CAPTIONS.token()!=getattr(self,"_caption_turn_token",None)
                                            and (self.post_wake or self.barge_in.is_playing))},
            "verifier": self.verifier.stats(),
            "barge_in": self.barge_in.stats(),
            "speech_turn": self.speech_turn_status(),
            "post_wake": self.post_wake,
            "listen_all": self.listen_all,
            "mic_muted": bool(CONFIG.get("mic_muted")),
            "mic_user_muted": bool(CONFIG.get("mic_user_muted", False)),
            "mic_lease_owner": MIC_LEASE.owner(),
            "mic_muted_owner": CONFIG.get("mic_muted_owner"),
            "voice_loop_enabled": bool(CONFIG.get("voice_loop", True)),
            "vad_telemetry": self.vad_telemetry.summary() if getattr(self, "vad_telemetry", None) is not None else {"status": "not_available"},
            "last_wake_persona": self.last_wake_persona,
            # what she answers to (editable — wake_words.get_wake_words())
            "wake_words": _wake_words_state(),
            # WHY SHE IS NOT LISTENING (2026-10-17): a Mic Lab take mutes
            # wake scoring by design; when it goes stale the dashboard used
            # to look simply broken. Published so F1/F6 can say so.
            "wake_scoring": ("muted by mic lab tap" if self._tap_chunks is not None
                             else "sleep gate" if _assistant_sleeping()
                             else "off" if self.listen_all else "active"),
            "worker_speaking": WORKER_SPEAKING,
            "activity": activity,
            "gpu_admission": admission,
            # tui4 sysrow (P4): LLM mode, service ports, GPU, uptime.
            # Best-effort — never let telemetry break the pipeline.
            **resources,
            **_gpu_stats(admission),
            # A cached resource sample must never overwrite the current provider.
            "llm_mode": activity.get("provider", {}).get("mode", "unknown"),
            # Live cross-phase status (top-level mirrors for simple consumers).
            "power_mode": power.get("requested_mode"),
            "active_persona": delivery.session_preset() or "default",
            "wake_lock": wake_state,
            "canvas": canvas_state,
            "autopilot": autopilot_state,
            "telemetry": stamp(),
        }

    def _gpu_admission_status(self):
        from voice_loop import gpu_resource_status
        return gpu_resource_status()

    def _tui4_stats(self) -> dict:
        # 2s cache — provider and socket probes don't belong on every
        # 0.5s UI poll (P4: keep /stats cheap; sysrow is 2s-fresh by design)
        import time as _now
        def live(sample):
            # Only resource probes are cached. Owner choices and process uptime
            # are sampled on every read, including changes made by another UI.
            selected_fields = {"ts", "gpu", "llm_mode", "persona", "tts_engine", "tts_backend",
                               "tts_endpoint", "asr_backend", "asr_endpoint", "uptime_s",
                               "asr_active_backend", "asr_active_endpoint"}
            out = {k: v for k, v in sample.items() if k not in selected_fields}
            out["llm_mode"] = _get_llm_mode_safe()
            out["persona"] = self.last_wake_persona
            out["uptime_s"] = max(0.0, _now.time() - self._t0)
            import voice_loop as _voice
            out["tts_engine"] = _voice.TTS_ENGINE
            try:
                from tts_endpoints import get_tts_config
                tts = get_tts_config()
                out["tts_backend"] = tts["backend"]
                out["tts_endpoint"] = tts["base_url"]
            except (OSError, ValueError, KeyError):
                out["tts_backend"] = "unknown"
                out["tts_endpoint"] = None
            client = getattr(self, "live_asr", None)
            session = getattr(client, "_session_config", None) or {}
            active = bool(getattr(client, "active", False))
            out["asr_active_backend"] = getattr(client, "backend", None) if active else None
            out["asr_active_endpoint"] = session.get("effective_ws") if active else None
            try:
                from live_asr import get_asr_config
                asr = get_asr_config()
                out["asr_backend"] = asr["backend"]
                out["asr_endpoint"] = asr["effective_ws"]
            except (OSError, ValueError, KeyError):
                out["asr_backend"] = "unknown"
                out["asr_endpoint"] = None
            from runtime_telemetry import resource_age
            out.update(resource_age(sample.get("ts", _now.time())))
            return out
        if (self._tui4_cache.get("ts", 0) + 2.0 > _now.time()
                and "ports" in self._tui4_cache):
            return live(self._tui4_cache)
        out: dict = {}
        try:
            import socket as _s
            ports = {}
            # raw TCP probes of the ASR WS port (:8765) make websockets log
            # "opening handshake failed" every poll — probe :8766 (HTTP admin)
            # instead and report it as the ASR port. Same for any other WS.
            # :8780 = the starlight-asr service (HTTP; TCP probe is silent).
            for p in (8771, 8766, 8780, 9880, 9881, 8081, 20128):
                try:
                    with _s.create_connection(("127.0.0.1", p), timeout=0.4):
                        ports[str(p)] = True
                except OSError:
                    ports[str(p)] = False
            # sysrow keeps showing 8765 for ASR — map the probe result over
            ports["8765"] = ports.get("8766", False)
            del ports["8766"]
            out["ports"] = ports
        except Exception:
            pass
        # KV governor readout (2026-09-23): what the TUI dash needs to show
        # ctx/KV state. Zero HTTP — vram_budget.STATE is already cached.
        try:
            from vram_budget import STATE as _kv_state, CTX_BASE, CTX_MIN, managed_context_allowed
            from brain import provider
            _local=provider.local_status()
            if (_kv_state.get("ctx") is not None
                    and _local.get("base_url")==provider.DEFAULT_LOCAL
                    and _local.get("model_file")=="MiniCPM5-2B-Q4_K_M.gguf"
                    and managed_context_allowed()):
                ctx = int(_kv_state["ctx"])
                applied = _kv_state.get("applied_ctx")
                out["kv"] = {
                    "ctx_target": ctx,
                    "ctx_applied": applied,
                    "pending": (applied is not None and applied != ctx),
                    "voices": _kv_state.get("voices"),
                    "asr": _kv_state.get("asr"),
                    "full": ctx >= CTX_BASE,
                    "at_floor": ctx <= CTX_MIN,
                }
        except Exception:
            pass
        out["ts"] = _now.time()
        self._tui4_cache = out
        return live(out)


# ── HTTP Debug Server ──────────────────────────────────
PIPELINE: VoicePipeline = None  # pyright: ignore[reportAssignmentType] — built in main() before any HTTP access
_CONTROL_TOKEN = secrets.token_urlsafe(32)
_CONTROL_BODY_LIMIT = 64 * 1024
_CANVAS_RENDER_BODY_LIMIT = 1024 * 1024
from chat_receipts import valid as _valid_chat_id, default_index as _chat_index
from durable_chat_receipts import DurableReceipts as _ChatReceipts
_CHAT_RECEIPTS = _ChatReceipts(index=_chat_index())
_CONTROL_METHODS = {"/permissions": {"GET"}, "/approvals": {"GET"},
                    "/approvals/decision": {"POST"}, "/config": {"GET", "POST"},
                    "/chat": {"POST"}, "/chat/result": {"GET"}, "/tools": {"GET"},
                    "/providers": {"GET"}, "/providers/config": {"POST"},
                    "/providers/test": {"POST"}, "/power/status": {"GET"},
                    "/power/mode": {"POST"}, "/power/lock": {"POST"},
                    "/power/unlock": {"POST"}, "/autopilot": {"GET"},
                    "/autopilot/config": {"POST"}, "/scan": {"POST"},
                    "/briefing": {"POST"}, "/look": {"POST"},
                    "/canvas": {"GET"}, "/canvas/events": {"GET"},
                    "/canvas/state": {"GET"}, "/canvas/history": {"GET"},
                    "/canvas/history/open": {"POST"}, "/canvas/render": {"POST"},
                    "/canvas/window": {"POST"}}


def _control_methods_for(path):
    """Return allowed control methods for an exact or Canvas-prefixed route."""
    methods = _CONTROL_METHODS.get(path)
    if methods is not None:
        return methods
    if path.startswith("/canvas/doc/") and len(path) > len("/canvas/doc/"):
        return {"GET"}
    if (path.startswith("/canvas/history/")
            and path != "/canvas/history/open"
            and len(path) > len("/canvas/history/")):
        return {"GET"}
    return None


# pi-lens-ignore: B950
class DebugHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, data: dict):
        body = json.dumps(data, indent=2, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        if getattr(self, "_control_response", False):
            self.send_header("Cache-Control", "no-store")
            self.send_header("Vary", "Origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            origin = self._local_control_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
        else:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self._safe_write(body)

    @staticmethod
    def _loopback_name(value):
        if not isinstance(value, str):
            return False
        if value.lower() == "localhost":
            return True
        try:
            address = ipaddress.ip_address(value)
            return address.is_loopback or bool(
                getattr(address, "ipv4_mapped", None)
                and address.ipv4_mapped.is_loopback)
        except ValueError:
            return False

    @classmethod
    def _local_authority(cls, value, *, origin=False):
        if (not isinstance(value, str) or not value or any(c.isspace() for c in value)
                or any(c in value for c in ("\\", "?", "#"))):
            return False
        try:
            parsed = urlparse(value if origin else "http://" + value)
            # Accessing port validates malformed and out-of-range ports.
            _ = parsed.port
            return (parsed.scheme in ("http", "https")
                    and cls._loopback_name(parsed.hostname)
                    and parsed.username is None and parsed.password is None
                    and not parsed.path and not parsed.params
                    and not parsed.query and not parsed.fragment)
        except (TypeError, ValueError):
            return False

    def _local_control_origin(self):
        values = self.headers.get_all("Origin", [])
        if len(values) == 1 and self._local_authority(values[0], origin=True):
            return values[0]
        return None

    def _allow_control(self, *, require_token=True):
        """The local UI can review commands; external websites cannot."""
        self._control_response = True
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        peer = self.client_address[0] if self.client_address else ""
        if (not self._loopback_name(peer) or len(hosts) != 1
                or not self._local_authority(hosts[0])
                or (origins and (len(origins) != 1 or self._local_control_origin() is None))
                or (not origins and self.headers.get("Sec-Fetch-Site", "").lower() == "cross-site")):
            self._send_json(403, {"error": "Control requires a loopback peer, Host and Origin."})
            return False
        if require_token:
            tokens = self.headers.get_all("X-Starlight-Control", [])
            if (len(tokens) != 1 or not secrets.compare_digest(
                    tokens[0].encode("utf-8"), _CONTROL_TOKEN.encode("ascii"))):
                self._send_json(403, {"error": "Control token missing or expired. Refresh permissions before another explicit action."})
                return False
        return True

    def _read_control_json(self, *, require_type=True, limit=_CONTROL_BODY_LIMIT):
        if require_type and self.headers.get_content_type() != "application/json":
            self._send_json(415, {"error": "Content-Type must be application/json."})
            return None
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") or len(lengths) != 1
                or not lengths[0].isascii() or not lengths[0].isdigit()):
            self._send_json(400, {"error": "A single Content-Length is required."})
            return None
        if len(lengths[0]) > max(8, len(str(limit))):
            self._send_json(413, {"error": f"JSON body exceeds {limit} bytes."})
            return None
        length = int(lengths[0])
        if not 0 < length <= limit:
            self._send_json(413 if length > limit else 400,
                            {"error": f"JSON body must be between 1 and {limit} bytes."})
            return None

        def unique_object(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError("Duplicate JSON key")
                result[key] = value
            return result

        def invalid_constant(value):
            raise ValueError("Non-finite JSON number")

        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError("Incomplete JSON body")
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                              parse_constant=invalid_constant)
            if not isinstance(body, dict):
                raise ValueError("Expected object")
        except (OSError, UnicodeError, ValueError, TypeError):
            self._send_json(400, {"error": "Expected a complete JSON object with unique keys."})
            return None
        return body

    def _send_canvas_html(self, html_text, csp, *, extra_headers=None):
        """Serve Canvas shell/document HTML with strict CSP and no caching."""
        body = html_text.encode("utf-8")
        self._control_response = True
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Security-Policy", csp or "default-src 'none'")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        origin = self._local_control_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self._safe_write(body)

    def _serve_canvas_events(self):
        """Stream Canvas state/document events over SSE until disconnect."""
        import queue as _queue
        from canvas.server import get_canvas, sse_format
        canvas = get_canvas()
        self._control_response = True
        self.protocol_version = "HTTP/1.1"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Vary", "Origin")
        origin = self._local_control_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.end_headers()
        self.close_connection = True
        channel = canvas.hub.subscribe()
        try:
            snap = canvas.snapshot()
            initial = sse_format("state", {
                "type": "state", "state": snap, "current": snap.get("current")})
            self.wfile.write(initial)
            self.wfile.flush()
            while True:
                try:
                    event = channel.get(timeout=15.0)
                except _queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                name = str(event.get("type") or "message")
                self.wfile.write(sse_format(name, event))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            canvas.hub.unsubscribe(channel)

    def do_OPTIONS(self):
        path = urlparse(self.path).path
        methods = _control_methods_for(path)
        if methods is None:
            self._send_json(404, {"error": "No control preflight for this route."})
            return
        if not self._allow_control(require_token=False):
            return
        method = self.headers.get("Access-Control-Request-Method", "")
        requested = {name.strip().lower() for name in
                     self.headers.get("Access-Control-Request-Headers", "").split(",") if name.strip()}
        if method not in methods or requested - {"content-type", "x-starlight-control"}:
            self._send_json(403, {"error": "Unsupported control method or headers."})
            return
        self.send_response(204)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Origin")
        origin = self._local_control_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", ", ".join(sorted(methods)))
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Starlight-Control")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _safe_write(self, data: bytes) -> bool:
        """Write a response body without dying when the client disconnects.

        The dashboard polls /stats and /status continuously and tears the
        connection down on page switches, navigation and Ctrl-C. Those
        disconnects surface as BrokenPipeError/ConnectionResetError on the
        server write, which used to propagate out of the handler and abort
        the request thread (visible as a BrokenPipeError traceback in the
        log and, in the worst case, killing an in-flight response).
        Returns False when the peer was already gone, so the caller can bail
        out quietly instead of retrying.
        """
        try:
            self.wfile.write(data)
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return False
        except OSError:
            return False

    def _query_param(self, name: str):
        """Return a URL query param value (or None)."""
        from urllib.parse import parse_qs
        qs = parse_qs(urlparse(self.path).query)
        vals = qs.get(name)
        return vals[0] if vals else None

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — base-class signature
        pass  # Silence HTTP request logging (was spamming /stats /events polls)

    def _canvas_get(self, path):
        if not self._allow_control(require_token=False):
            return
        from canvas.server import get_canvas
        canvas = get_canvas()
        if path == "/canvas":
            from canvas.server import SHELL_CSP, shell_html
            self._send_canvas_html(shell_html(), SHELL_CSP)
            return
        if path == "/canvas/events":
            self._serve_canvas_events()
            return
        if path == "/canvas/state":
            self._send_json(200, canvas.status())
            return
        if path == "/canvas/history":
            self._send_json(200, canvas.history())
            return
        if path.startswith("/canvas/doc/"):
            doc = canvas.get_document(path[len("/canvas/doc/"):])
            if doc is None:
                self._send_json(404, {
                    "status": "error", "verified": False,
                    "error": "Canvas document not found."})
                return
            self._send_canvas_html(doc["html"], doc.get("csp"))
            return
        if path.startswith("/canvas/history/"):
            name = path[len("/canvas/history/"):]
            try:
                from canvas import renderer
                html_text, csp, _info = renderer.read_report(name)
            except (ValueError, OSError):
                self._send_json(404, {
                    "status": "error", "verified": False,
                    "error": "Canvas report not found."})
                return
            self._send_canvas_html(html_text, csp)
            return
        self._send_json(404, {"error": "Canvas route not found."})

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/canvas" or path.startswith("/canvas/"):
            self._canvas_get(path)
            return

        if path == "/power/status":
            if self._allow_control(require_token=False):
                self._send_json(200,voice_controls.status())
            return
        if path == "/autopilot":
            if self._allow_control(require_token=False):
                self._send_json(200, voice_controls.autopilot_state())
            return
        if path == "/providers":
            if not self._allow_control(require_token=False):
                return
            try:
                from brain.provider_settings import snapshot
                self._send_json(200, snapshot())
            except (OSError, ValueError, RuntimeError, KeyError):
                self._send_json(500, {"ok": False, "error": "Could not read provider configuration."})

        elif path == "/permissions":
            if not self._allow_control(require_token=False):
                return
            from desktop.access import status
            self._send_json(200, {**status(), "control_token": _CONTROL_TOKEN})

        elif path == "/chat/result":
            if not self._allow_control():
                return
            ident = self._query_param("id")
            if not _valid_chat_id(ident):
                self._send_json(400, {"error":"Provide the exact 32-character chat request ID."})
                return
            result = _CHAT_RECEIPTS.lookup(ident)
            if result is None:
                self._send_json(200, {"request_id":ident,"request_state":"unknown"})
            else:
                self._send_json(200, result)

        elif path == "/approvals":
            if not self._allow_control():
                return
            try:
                from desktop.terminal import pending
                self._send_json(200, {"pending": pending()})
            except (OSError, ValueError, RuntimeError):
                self._send_json(500, {"error": "Could not read pending approvals."})

        elif path == "/health":
            from runtime_telemetry import stamp
            import memory_consolidator
            self._send_json(200, {"status": "ok", "running": PIPELINE.running, "telemetry": stamp(),
                                  "memory": memory_consolidator.watcher_status(),
                                  "foreground_busy": _memory_consolidation_busy()})

        elif path == "/stt/session":
            self._send_json(200,CAPTIONS.status())

        elif path == "/stats":
            self._send_json(200, PIPELINE.stats())

        elif path == "/voice/diagnostics":
            from voice_diagnostics import VOICE_DIAGNOSTICS
            snap=VOICE_DIAGNOSTICS.snapshot()
            capture=getattr(PIPELINE,"capture",None)
            vad=getattr(PIPELINE,"vad",None)
            gate=getattr(PIPELINE,"vad_gate",None) or getattr(getattr(PIPELINE,"wake",None),"vad_gate",None)
            cfg=_asr_config_block()
            snap["input"]={"capture_active":bool(getattr(capture,"running",False))}
            for key,attr in (("rms","rms_meter"),("peak","peak_meter"),
                             ("native_rate","native_rate"),("target_rate","target_rate"),
                             ("chunks_per_sec","chunks_per_sec")):
                value=diagnostic_number(getattr(capture,attr,None))
                if value is not None:snap["input"][key]=round(value,4)
            snap["vad"]={"enabled":bool(CONFIG.get("vad",{}).get("enabled",True))}
            for label,value in (("threshold",getattr(gate,"speech_on",getattr(vad,"speech_threshold",None))),
                                ("silence_ms",getattr(vad,"silence_threshold",None)),
                                ("mean_frame_ms",getattr(gate,"mean_frame_ms",None))):
                value=diagnostic_number(value)
                if value is not None:snap["vad"][label]=round(value*1000 if label=="silence_ms" else value,3)
            snap["input"]["muted"]=bool(CONFIG.get("mic_muted",False))
            snap["asr"]={"backend":cfg.get("backend","unknown"),"streaming":_asr_live_on()}
            client=getattr(PIPELINE,"live_asr",None)
            if client is not None:
                try:
                    stats=client.stats()
                    for key in ("first_partial_ms","finish_latency_ms","sent_ms","suppressed_ms"):
                        value=diagnostic_number(stats.get(key))
                        if value is not None:snap["asr"][key]=round(value,1)
                except (AttributeError,TypeError,ValueError):
                    pass
            self._send_json(200,snap)


        elif path == "/activity":
            self._send_json(200,_activity_snapshot())

        elif path == "/mic":
            # MIC SETTINGS (2026-08-18): current device + available inputs.
            try:
                self._send_json(200, {
                    "current": PIPELINE.capture.current_device(),
                    "inputs": PIPELINE.capture.list_inputs(),
                    "levels": {
                        "rms": PIPELINE.capture.rms_meter,
                        "peak": PIPELINE.capture.peak_meter,
                    },
                })
            except Exception as e:
                self._send_json(500, {"status": "error", "error": str(e)})

        elif path == "/sysmon":
            # System monitor snapshot + alert history (GOAL.md K)
            try:
                mon = getattr(PIPELINE, "sysmon", None)
                if mon:
                    self._send_json(200, {
                        "snapshot": mon.snapshot(),
                        "alerts": [
                            {"level": a.level, "key": a.key, "message": a.message,
                             "ts": round(a.ts, 1)}
                            for a in mon.alerts[-20:]
                        ],
                    })
                else:
                    self._send_json(200, {"snapshot": {}, "alerts": [], "note": "monitor not started"})
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        elif path == "/heartbeat":
            # Heartbeat status — her spontaneous inner life (GOAL.md M)
            try:
                hb = getattr(PIPELINE, "heartbeat", None)
                self._send_json(200, hb.status() if hb else {"enabled": False})
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        elif path == "/predict":
            # Prediction engine — what Starlight likely wants next (GOAL.md E)
            try:
                from predict_engine import predict, suggest
                self._send_json(200, {
                    "predictions": predict(),
                    "suggestion": suggest(),
                })
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        elif path == "/thinking":
            # THINKING (2026-08-21): live view of Moonlight's reasoning while
            # a turn generates (reasoning_content from the LLM stream).
            # ?tail=N returns only the last N chars of the current thought.
            try:
                import thinking
                snap = thinking.snapshot()
                tail = self._query_param("tail")
                if tail and snap.get("text"):
                    try:
                        snap["text"] = snap["text"][-int(tail):]
                    except ValueError:
                        pass
                # LOCAL-LLM FALLBACK: MiniCPM5-2B emits no reasoning_content —
                # surface what she's HEARING instead so HER MIND stays alive.
                if (not snap.get("text") and PIPELINE is not None and not wake_lock.locked()
                        and not getattr(PIPELINE, "_private_asr", False)):
                    hearing = ""
                    try:
                        hearing = getattr(PIPELINE.semantic_vad, "transcript", "") or ""
                    except Exception:
                        hearing = ""
                    if not hearing and PIPELINE.live_asr is not None:
                        try:
                            hearing = getattr(PIPELINE.live_asr, "last_partial", "") or ""
                        except Exception:
                            hearing = ""
                    if hearing and not voice_controls.private_audio(hearing):
                        snap["text"] = f"(hearing) {hearing}"
                        snap["active"] = True
                self._send_json(200, snap)
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        elif path == "/body":
            # Organism self-model — cells/heart/brain living report (GOAL.md M)
            try:
                from organism import body_scan, feeling
                s = body_scan(PIPELINE)
                s["feeling"] = feeling(PIPELINE)
                self._send_json(200, s)
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        elif path == "/aware":
            # Peak awareness — fused moment of consciousness (GOAL.md M)
            try:
                from awareness import aware_moment, feel_life
                m = aware_moment()
                m["feel"] = feel_life()
                self._send_json(200, m)
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        elif path == "/whoami":
            # Identity — who is speaking (GOAL.md E)
            try:
                from identity import identify, is_starlight, whoami
                src = self._query_param("source") or "local"
                uid = self._query_param("uid") or ""
                who = identify(src, uid)
                self._send_json(200, {
                    "speaker": who,
                    "is_starlight": is_starlight(src, uid),
                    "whoami": whoami(),
                })
            except Exception as e:
                self._send_json(500, {"error": str(e)})

        elif path == "/memory":
            # Conversation-memory state for the TUI: how many turns are loaded
            # per persona + total log size.
            try:
                from voice_loop import _SHARED_HISTORY, CONVO_LOG_PATH
                per = {p: len(v) for p, v in _SHARED_HISTORY.items()}
                log_lines = 0
                if os.path.exists(CONVO_LOG_PATH):
                    with open(CONVO_LOG_PATH, "r", encoding="utf-8") as f:
                        log_lines = sum(1 for _ in f)
                self._send_json(200, {
                    "loaded": True,
                    "turns_per_persona": per,
                    "total_msgs": sum(per.values()),
                    "log_entries": log_lines,
                })
            except Exception as e:
                self._send_json(200, {"loaded": False, "error": str(e)})

        elif path == "/tools":
            # A query executes an action; a plain listing remains read-only.
            q = self._query_param("q")
            if q and not self._allow_control(require_token=False):
                return
            try:
                from tool_engine import list_tools, run_tool
                if q:
                    reply = run_tool(q)
                    self._send_json(200, {"query": q, "reply": reply,
                                          "handled": reply is not None})
                else:
                    self._send_json(200, {"tools": list_tools()})
            except Exception as e:
                self._send_json(200, {"error": str(e)})

        elif path == "/skills":
            # Hermes skills bridge: list/search/get without Hermes dependency.
            try:
                from skills_bridge import list_skills, search_skills, get_skill
                q = self._query_param("q")
                name = self._query_param("name")
                if name:
                    skill = get_skill(name)
                    self._send_json(200, skill or {"error": f"skill '{name}' not found"})
                elif q:
                    self._send_json(200, {"matches": search_skills(q)})
                else:
                    skills = list_skills()
                    self._send_json(200, {"count": len(skills), "skills": skills})
            except Exception as e:
                self._send_json(200, {"error": str(e)})

        elif path == "/agents":
            # Agent bridge: live Hermes/Pi/Prime sessions + services + GPU.
            try:
                from agent_bridge import overview
                self._send_json(200, overview())
            except Exception as e:
                self._send_json(200, {"error": str(e)})

        elif path == "/events":
            with EVENT_LOCK:
                events = list(EVENT_LOG[-50:])
            self._send_json(200, {"events": events, "count": len(events)})

        elif path == "/timeline":
            # Return the full event log as a timeline
            with EVENT_LOCK:
                events = list(EVENT_LOG)
            self._send_json(200, {"timeline": events, "count": len(events)})

        elif path == "/debug/wake":
            # Piggyback live phases on the existing bounded meter feed.
            # Avoid the provider, job and file lookups in a full /activity.
            from brain.activity import active_tasks
            from runtime_telemetry import stamp
            g = PIPELINE.vad_gate
            self._send_json(200, {
                "active": active_tasks(),
                "playing": PIPELINE.barge_in.is_playing,
                "telemetry": stamp(),
                "wake": PIPELINE.wake.stats(),
                "capture": PIPELINE.capture.stats(),
                "vad": PIPELINE.vad.stats(),
                "vad_gate": {
                    "is_speech": g.in_speech,
                    "prob": round(g.last_prob, 4),
                    "speech_on": g.speech_on,
                    "speech_off": g.speech_off,
                    "mean_frame_ms": round(g.mean_frame_ms, 3),
                    "speech_frames": g.speech_frames,
                    "chunks_seen": g.chunks_seen,
                    "silent_chunks_skipped": PIPELINE.wake._silent_chunks_skipped,
                    "silence_floor": getattr(g, "silence_floor", 0.0),
                    "silence_skips": getattr(g, "silence_skips", 0),
                    "mic_age_s": round(PIPELINE.capture.last_chunk_age_s(), 1),
                },
                "vad_telemetry": PIPELINE.vad_telemetry.summary() if getattr(PIPELINE, "vad_telemetry", None) is not None else {"status": "not_available"},
                "post_wake": PIPELINE.post_wake,
            })

        elif path == "/debug/wake/replay":
            # F5 wake_replay switch (real replay, not telemetry): re-fire the
            # same _on_wake handler a real wake word uses. Rejected while a
            # reply is playing (would collide with barge-in).
            if PIPELINE.barge_in.is_playing:
                self._send_json(409, {"ok": False, "error": "tts playing — try again after it finishes"})
            else:
                persona = PIPELINE.last_wake_persona or "moonlight"
                PIPELINE._on_wake({"persona": persona, "confidence": 0.99})
                self._send_json(200, {"ok": True, "persona": persona})

        elif path == "/tts/playing":
            self._send_json(200, {"tts_playing": PIPELINE.barge_in.is_playing})

        elif path == "/config":
            # HOLO-DECK H3: expose live-tunable voice-pipeline config.
            import voice_loop as _vl
            from desktop.access import mode as execution_access
            from tts_runtime import capabilities as tts_capabilities
            _tts = tts_capabilities()
            self._send_json(200, {
                "execution_access": execution_access(),
                "vad": {
                    "silence_threshold": CONFIG["vad"]["silence_threshold"],
                    "speech_confidence": CONFIG["vad"]["speech_confidence"],
                    "semantic_enabled": CONFIG["vad"]["semantic_enabled"],
                    "semantic_min_silence": CONFIG["vad"]["semantic_min_silence"],
                    "semantic_max_hold": CONFIG["vad"]["semantic_max_hold"],
                    "enabled": CONFIG["vad"].get("enabled", True),
                },
                "vad_gate": {
                    "speech_on": CONFIG["vad_gate"]["speech_on"],
                    "warmup_frames": CONFIG["vad_gate"]["warmup_frames"],
                    "smooth_window_size": CONFIG["vad_gate"]["smooth_window_size"],
                    "pad_start_frame": CONFIG["vad_gate"]["pad_start_frame"],
                    "min_speech_frame": CONFIG["vad_gate"]["min_speech_frame"],
                    "min_silence_frame": CONFIG["vad_gate"]["min_silence_frame"],
                    "silence_floor": CONFIG["vad_gate"].get("silence_floor", 0.001),
                    "backend": getattr(PIPELINE.vad_gate, "_backend_name", "unknown"),
                    "live_tunable": ["speech_on", "warmup_frames"],
                    "requires_restart": ["smooth_window_size", "pad_start_frame",
                                         "min_speech_frame", "min_silence_frame"],
                },
                "voice_loop": CONFIG.get("voice_loop", True),
                "chat_speak": CONFIG.get("chat_speak", True),
                "mic_muted": CONFIG.get("mic_muted", False),
                "mic_user_muted": CONFIG.get("mic_user_muted", False),
                "persona": PIPELINE.last_wake_persona,
                "llm_stream": CONFIG.get("llm_stream", True),
                "predict": CONFIG.get("predict", True),
                "wake": {"threshold": CONFIG["wake"]["threshold"]},
                "backchannel": {"enabled": CONFIG.get("backchannel", {}).get("enabled", True)},
                "aec": {"enabled": CONFIG.get("aec", {}).get("enabled", True)},
                "barge_in": {
                    "rms_threshold": CONFIG["barge_in"]["rms_threshold"],
                    "rms_duration": CONFIG["barge_in"]["rms_duration"],
                },
                "clap": {"enabled": CONFIG.get(
                    "clap", {}).get("enabled", True)},
                "heartbeat": {
                    "enabled": getattr(
                        getattr(PIPELINE, "heartbeat", None),
                        "enabled", False)},
                "verify": {"enabled": getattr(
                    getattr(PIPELINE, "verifier", None), "enabled", False)},
                "fast_reply": CONFIG.get("fast_reply", True),
                "llm_reasoning": CONFIG.get("llm_reasoning", True),
                "tts_engine": _vl.TTS_ENGINE,
                "tts_stream": bool(_vl.TTS_STREAM_ENABLED),
                "tts_stream_supported": bool(_tts["streaming_supported"] and _vl.TTS_ENGINE != "pocket"),
                "tts": _tts,
                "settings_error": CONFIG.get("settings_error"),
                "asr": _asr_config_block(),
                "asr_streaming": _asr_live_on(),
                "asr_vad_gate": _asr_stream_flags()["vad_gate"],
                "asr_smart_endpoint": _asr_stream_flags()["smart_endpoint"],
                "llm": _llm_config_block(),
                # WAKE SWITCH v2 (2026-09-21) + LLM mode echo — the TUI
                # rows read these; /stats llm_mode is the same value.
                "listen_all": bool(getattr(PIPELINE, "listen_all", False)),
                "llm_mode": _get_llm_mode_safe(),
            })

        elif path in ("/jarvis", "/ui", "/"):
            # Jarvis visualizer UI (same-origin → no CORS, polls /debug/wake etc.)
            ui = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jarvis_ui.html")
            try:
                with open(ui, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self._safe_write(body)
            except Exception:
                self._send_json(404, {"error": "jarvis_ui.html missing"})

        elif path == "/last_result":
            # Last transcript + response from event log
            with EVENT_LOCK:
                events = list(EVENT_LOG)
            last_transcript = ""
            last_response = ""
            last_persona = ""
            for ev in reversed(events):
                ev_name = ev.get("event", "")
                ev_data = ev.get("data", {})
                if ev_name == "VoiceLoopComplete" and not last_transcript:
                    last_transcript = ev_data.get("transcript", "")
                    last_response = ev_data.get("response", "")
                if ev_name == "WakeDetected" and not last_persona:
                    last_persona = ev_data.get("persona", "")
                if last_transcript and last_persona:
                    break
            self._send_json(200, {
                "transcript": last_transcript,
                "response": last_response,
                "persona": last_persona,
            })

        elif path == "/perf":
            # Performance states: per-stage latency from recent turns +
            # rolling averages + system resource snapshot.
            with EVENT_LOCK:
                events = list(EVENT_LOG)
            turns = []
            for ev in events:
                if ev.get("event") == "VoiceLoopComplete":
                    d = ev.get("data", {})
                    turns.append({
                        # log_event() stores the epoch under "timestamp" —
                        # reading "ts" with a 0 default handed every turn
                        # ts:0, so /perf could not order or age a turn.
                        "ts": ev.get("timestamp") or 0,
                        "transcript": d.get("transcript", "")[:60],
                        "total_ms": round(d.get("latency", 0) * 1000),
                        "stage_ms": d.get("stage_ms", {}),
                    })
            recent = turns[-20:]
            # Rolling averages per stage
            stages = ("asr_ms", "llm_ttft_ms", "tts_first_sentence_ms",
                      "first_audio_out_ms")
            avg = {}
            for s in stages:
                vals = [t["stage_ms"][s] for t in recent if s in t.get("stage_ms", {})]
                if vals:
                    avg[s] = round(sum(vals) / len(vals))
            totals = [t["total_ms"] for t in recent if t["total_ms"]]
            # System snapshot
            sysinfo = {}
            try:
                import shutil
                du = shutil.disk_usage("/")
                sysinfo["disk_free_gb"] = round(du.free / 1024**3, 1)
            except Exception:
                pass
            try:
                with open("/proc/loadavg") as f:
                    sysinfo["load_1m"] = float(f.read().split()[0])
            except Exception:
                pass
            try:
                with open("/proc/meminfo") as f:
                    mi = {}
                    for line in f:
                        k, _, v = line.partition(":")
                        mi[k.strip()] = int(v.strip().split()[0])
                    sysinfo["ram_used_gb"] = round(
                        (mi.get("MemTotal", 0) - mi.get("MemAvailable", 0)) / 1024**2, 1)
                    sysinfo["ram_total_gb"] = round(mi.get("MemTotal", 0) / 1024**2, 1)
            except Exception:
                pass
            # Reuse the resource monitor's bounded sample instead of
            # spawning a separate driver subprocess on every dashboard.
            from voice_loop import gpu_resource_status
            admission = gpu_resource_status()
            gpu = admission.get("gpu")
            if gpu and admission.get("fresh"):
                sysinfo.update(vram_used_mb=gpu["used_mib"], vram_free_mb=gpu["free_mib"],
                               vram_total_mb=gpu["total_mib"], gpu_util_pct=gpu["util_pct"],
                               gpu_sample_age_s=admission.get("sample_age_s"))
            self._send_json(200, {
                "turns": recent[-10:],
                "turn_count": len(turns),
                "avg_stage_ms": avg,
                "avg_total_ms": round(sum(totals) / len(totals)) if totals else 0,
                "best_total_ms": min(totals) if totals else 0,
                "worst_total_ms": max(totals) if totals else 0,
                "system": sysinfo,
            })

        else:
            self._send_json(404, {"error": f"unknown path: {path}"})

    @staticmethod
    def _canvas_error(exc):
        message = str(exc) or "Canvas request failed."
        return {"status": "error", "verified": False,
                "error": message, "message": message}

    def _canvas_post(self, path):
        if not self._allow_control(require_token=False):
            return
        if wake_lock.locked():
            self._send_json(423, {"ok": False, "verified": False, "error": "Locked. Use /power/unlock."})
            return
        from canvas.server import get_canvas
        canvas = get_canvas()
        if path == "/canvas/render":
            body = self._read_control_json(limit=_CANVAS_RENDER_BODY_LIMIT)
            if body is None:
                return
            try:
                receipt = canvas.render(body)
            except (ValueError, OSError) as exc:
                self._send_json(400, self._canvas_error(exc))
                return
            except Exception:
                self._send_json(500, {
                    "status": "error", "verified": False,
                    "error": "Canvas could not render this document.",
                    "message": "Canvas could not render this document."})
                return
            self._send_json(200, receipt)
            return
        body = self._read_control_json()
        if body is None:
            return
        if path == "/canvas/window":
            action = body.get("action")
            if not isinstance(action, str) or not action.strip():
                self._send_json(400, self._canvas_error("Canvas action is required."))
                return
            fields = {key: value for key, value in body.items() if key != "action"}
            try:
                receipt = canvas.command(action.strip().lower(), **fields)
            except (ValueError, OSError) as exc:
                self._send_json(400, self._canvas_error(exc))
                return
            self._send_json(200, receipt)
            return
        if path == "/canvas/history/open":
            try:
                receipt = canvas.open_history(body.get("name"))
            except (ValueError, OSError) as exc:
                self._send_json(400, self._canvas_error(exc))
                return
            self._send_json(200, receipt)
            return
        self._send_json(404, {"error": "Canvas route not found."})

    def do_POST(self):
        path = urlparse(self.path).path
        if path in ("/canvas/render", "/canvas/window", "/canvas/history/open"):
            self._canvas_post(path)
            return
        if path in ("/power/mode","/power/lock","/power/unlock"):
            if not self._allow_control():
                return
            body=self._read_control_json()
            if body is None:
                return
            if wake_lock.locked() and path!="/power/unlock":
                self._send_json(423,{"ok":False,"error":"Locked. Unlock first."})
                return
            try:
                result=voice_controls.http(path,body)
            except (ValueError,TypeError):
                self._send_json(400,{"ok":False,"error":"Check the power control fields."})
            except (OSError,RuntimeError):
                self._send_json(503,{"ok":False,"error":"Control unavailable. Check status before retrying."})
            else:
                self._send_json(200 if result.get("ok") else 503,result)
            return
        if path == "/autopilot/config":
            if not self._allow_control():
                return
            body = self._read_control_json()
            if body is None:
                return
            if wake_lock.locked():
                self._send_json(423, {"ok": False, "error": "Locked. Unlock first."})
                return
            try:
                from brain import autopilot as autopilot_mod
                result = autopilot_mod.get_autopilot().configure(body)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
            except (OSError, RuntimeError):
                self._send_json(503, {"ok": False, "error": "Autopilot settings unavailable. Check status before retrying."})
            else:
                self._send_json(200, result)
            return
        if path == "/scan":
            if not self._allow_control():
                return
            body = self._read_control_json()
            if body is None:
                return
            if wake_lock.locked():
                self._send_json(423, {"ok": False, "status": "error", "verified": False,
                                      "error": "Locked. Use /power/unlock."})
                return
            if set(body) - {"scope"} or not isinstance(body.get("scope", "quick"), str):
                self._send_json(400, {"ok": False, "status": "error", "verified": False,
                                      "error": "Use only the optional scope field."})
                return
            try:
                from desktop import system_care
                receipt = system_care.system_deep_scan(body.get("scope", "quick"))
            except Exception:
                self._send_json(500, {"ok": False, "status": "error", "verified": False,
                                      "error": "System scan failed."})
                return
            self._send_json(200 if receipt.get("status") == "completed" else 400, receipt)
            return
        if path == "/briefing":
            if not self._allow_control():
                return
            body = self._read_control_json()
            if body is None:
                return
            if wake_lock.locked():
                self._send_json(423, {"ok": False, "status": "error", "verified": False,
                                      "error": "Locked. Use /power/unlock."})
                return
            if set(body) - {"scope"} or body.get("scope", "daily") not in ("daily", "weekly", "news"):
                self._send_json(400, {"ok": False, "status": "error", "verified": False,
                                      "error": "Choose daily, weekly or news."})
                return
            try:
                from brain import briefing
                receipt = briefing.build_briefing(body.get("scope", "daily"))
            except Exception:
                self._send_json(500, {"ok": False, "status": "error", "verified": False,
                                      "error": "Briefing failed."})
                return
            self._send_json(200 if receipt.get("status") == "completed" else 400, receipt)
            return
        if path == "/look":
            if not self._allow_control():
                return
            body = self._read_control_json()
            if body is None:
                return
            if wake_lock.locked():
                self._send_json(423, {"ok": False, "status": "error", "verified": False,
                                      "error": "Locked. Use /power/unlock."})
                return
            target = body.get("target", "window")
            mapped = {"window": "active_window", "screen": "full"}
            if set(body) - {"target"} or target not in mapped:
                self._send_json(400, {"ok": False, "status": "error", "verified": False,
                                      "error": "Choose window or screen."})
                return
            try:
                from desktop import screen_vision
                receipt = screen_vision.dispatch(
                    {"action": "read_text", "target": mapped[target]})
            except Exception:
                self._send_json(500, {"ok": False, "status": "error", "verified": False,
                                      "error": "Screen look failed."})
                return
            self._send_json(200 if receipt.get("status") in ("completed", "empty") else 400,
                            receipt)
            return
        if path == "/chat" and not self._allow_control(require_token=False):
            return
        if wake_lock.locked() and path in ("/chat","/approvals/decision","/wake/test","/transcript",
                                           "/providers/test","/tts/playing","/mic","/mic/record"):
            self._send_json(423,{"ok":False,"error":"Locked. Use /power/unlock."})
            return
        if path in ("/providers/config", "/providers/test"):
            if not self._allow_control():
                return
            body = self._read_control_json()
            if body is None:
                return
            from brain.provider_settings import configure, test_connection, SettingsError
            try:
                result = configure(body) if path == "/providers/config" else test_connection(body)
                self._send_json(200, result)
            except SettingsError as exc:
                self._send_json(exc.status, {"ok": False, "error": str(exc)})
            except ValueError:
                self._send_json(400, {"ok": False, "error": "Invalid provider configuration."})
            except (OSError, RuntimeError, KeyError):
                self._send_json(500, {"ok": False, "error": "Could not complete the provider operation. Inspect current settings before retrying."})
            return

        if path == "/approvals/decision":
            if not self._allow_control():
                return
            body = self._read_control_json()
            if body is None:
                return
            if (set(body) != {"item", "approve"} or type(body["approve"]) is not bool
                    or not isinstance(body["item"], dict)
                    or not isinstance(body["item"].get("id"), str)):
                self._send_json(400, {"error": "Provide the exact displayed item and a boolean approve value."})
                return
            try:
                from desktop.terminal import decide
                receipt = decide(body["item"], body["approve"])
                self._send_json(200, {"ok": True, "receipt": receipt})
            except (FileNotFoundError, ValueError, KeyError, TypeError) as exc:
                self._send_json(409, {"ok": False, "error": str(exc)})
            except (OSError, RuntimeError):
                self._send_json(500, {"ok": False, "error": "Could not complete approval. Check its recorded status before retrying."})
            return

        if path == "/config":
            # Every settings write requires the existing owner control nonce.
            if not self._allow_control():
                return
            # Reject malformed permission changes before touching any other
            # config field. Other valid legacy config requests stay compatible.
            body = self._read_control_json(require_type=False)
            if body is None:
                return
            if "execution_access" in body:
                if not self._allow_control():
                    return
                if self.headers.get_content_type() != "application/json":
                    self._send_json(415, {"error": "Content-Type must be application/json."})
                    return
                if type(body["execution_access"]) is not str or body["execution_access"] not in ("ask", "system"):
                    self._send_json(400, {"error": "execution_access must be ask or system."})
                    return
        else:
            try:
                length = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                length = 0
            body = {}
            if length:
                try:
                    body = json.loads(self.rfile.read(length))
                except Exception:
                    pass

        if path == "/tts/playing":
            playing = bool(body.get("playing", False))
            if playing and body.get("only_if_idle") and (
                PIPELINE.post_wake or PIPELINE.barge_in.is_playing
                or PIPELINE.cmd_buf.is_recording
            ):
                self._send_json(409, {"status": "busy"})
                return
            PIPELINE.set_tts_playing(playing, listen=bool(body.get("listen", True)))
            self._send_json(200, {"status": "ok", "playing": playing})
        elif path == "/stt/session":
            if (wake_lock.locked() or not power_modes.enabled("stt")) and body.get("action") != "release":
                self._send_json(423, {"status": "paused", "error": "Live captions are paused."})
                return
            # Reserve the next caption turn even while an existing reply
            # finishes. Do not steal its recording, playback or task.
            busy=(bool(CONFIG.get("mic_muted")) or getattr(PIPELINE,"_tap_chunks",None) is not None)
            status,payload=CAPTIONS.request(body.get("action"),body.get("owner"),body.get("token"),busy=busy)
            self._send_json(status,payload)
        elif path == "/mic":
            # MIC SETTINGS (2026-08-18): switch input device.
            # body: {"device": "default"|"analog"|"bluetooth"|<idx>}
            # RESTART-BASED: set_device() validates + persists the pref, then we
            # trigger a CLEAN SERVICE RESTART to apply it (the old in-place
            # PortAudio hot-swap SIGABRTed the process). Conversation memory
            # persists via JSONL so the restart is seamless.
            dev = body.get("device", "default")
            try:
                if isinstance(dev, str) and dev.isdigit():
                    dev = int(dev)
                res = PIPELINE.capture.set_device(dev)
                log_event("MicDeviceChanged", res)
                self._send_json(200, res)
                if res.get("status") == "ok":
                    # Schedule a clean restart AFTER this response is flushed.
                    threading.Timer(0.5, lambda: subprocess.run(
                        ["systemctl", "--user", "restart", "starlight-voice-loop"],
                        check=False)).start()
            except Exception as e:
                self._send_json(500, {"status": "error", "error": str(e)})
        elif path == "/mic/record":
            # MIC LAB (2026-09-02): record a take through the LIVE capture
            # path. The pipeline loop appends post-AEC chunks to _tap_chunks
            # while the tap is active — identical audio the wake models see,
            # and all wake triggers are muted for the duration. body:
            # {"seconds": 4, "path": "/abs/dir/word_000.wav"} → the wav is
            # written at `path` (parent dirs must exist).
            try:
                secs = min(max(float(body.get("seconds", 4)), 1.0), 15.0)
            except (TypeError, ValueError):
                self._send_json(400, {"status": "error",
                                      "error": "invalid 'seconds'"})
                return
            out = body.get("path", "")
            if not out or not os.path.isabs(out):
                self._send_json(400, {"status": "error",
                                      "error": "need absolute 'path'"})
            else:
                try:
                    gate = wake_lock.controller()
                    generation = gate.generation
                    if gate.locked or gate.bypass_asr:
                        self._send_json(423, {"status": "paused", "error": "Mic lab is paused."})
                        return
                    PIPELINE._tap_chunks = []
                    PIPELINE._tap_since = time.time()
                    time.sleep(secs)
                    if gate.locked or gate.bypass_asr or gate.generation != generation:
                        self._send_json(423, {"status": "paused", "error": "Recording cancelled."})
                        return
                    chunks = PIPELINE._tap_chunks
                    PIPELINE._tap_chunks = None
                    PIPELINE._tap_since = 0.0
                    audio = (np.concatenate(chunks).astype(np.int16)
                             if chunks else np.zeros(1, dtype=np.int16))
                    with _wave.open(out, "wb") as w:
                        w.setnchannels(1)
                        w.setsampwidth(2)
                        w.setframerate(16000)
                        w.writeframes(audio.tobytes())
                    self._send_json(200, {
                        "status": "ok", "path": out,
                        "seconds": round(len(audio) / 16000.0, 2),
                        "chunks": len(chunks) if chunks else 0})
                except Exception as e:
                    self._send_json(500, {"status": "error", "error": str(e)})
                finally:
                    # ALWAYS release the mute, whatever happened above
                    # (client disconnect, exception, KeyboardInterrupt)
                    PIPELINE._tap_chunks = None
                    PIPELINE._tap_since = 0.0
        elif path == "/config":
            import runtime_settings
            import runtime_apply
            try:
                body = runtime_settings.validate_updates(body)
            except runtime_settings.ValidationError as exc:
                self._send_json(400, {"status": "error", "ok": False,
                                     "error": str(exc), "changed": {}})
                return
            with runtime_settings.UPDATE_LOCK:
                changed = runtime_apply.apply(body, config=CONFIG, pipeline=PIPELINE,
                                              mic_update=_apply_mic_config)
                errors = {key: value for key, value in changed.items()
                          if key.endswith("_error")}
                persisted = not bool(errors)
                accepted = runtime_settings.successful_updates(body, changed)
                if accepted:
                    try:
                        runtime_settings.persist_updates(accepted)
                    except (runtime_settings.StorageError, runtime_settings.ValidationError) as exc:
                        persisted = False
                        errors["persistence_error"] = (
                            "Changes are active, but saving them failed; inspect before retrying."
                            if not getattr(exc, "committed", False) else
                            "Changes are active and were written, but durability is uncertain; inspect before retrying.")
                if not changed:
                    errors["config_error"] = "No requested setting was applied."
                result = {"status": "partial" if errors else "ok", "ok": not errors,
                          "changed": changed, "persisted": persisted}
                if errors:
                    result.update(error="Some requested settings could not be applied or saved.",
                                  errors=errors)
                log_event("ConfigChanged", {"changed": changed, "persisted": persisted,
                                           "ok": not errors})
                self._send_json(409 if errors else 200, result)

        elif path == "/transcript":
            partial = body.get("text", "")
            PIPELINE.update_transcript(partial)
            self._send_json(200, {"status": "ok", "semantic_complete": PIPELINE.semantic_vad.is_complete()})

        elif path == "/wake/test":
            persona = body.get("persona", "moonlight")
            PIPELINE._on_wake({"persona": persona, "confidence": 1.0})
            self._send_json(200, {"status": "ok", "persona": persona})

        elif path == "/chat":
            # TEXT BOX (2026-08-16): type to talk — full persona pipeline
            # (fast-reply → intent → LLM → TTS) with a typed transcript.
            # Body: {"text": str, "persona": "moonlight"|"zero_two",
            #        "speak": bool (default true), "wait": bool (default true)}
            text = (body.get("text") or "").strip()
            persona = body.get("persona") or PIPELINE.last_wake_persona or "moonlight"
            if persona not in ("moonlight", "zero_two"):
                persona = "moonlight"
            speak = bool(body.get("speak", CONFIG.get("chat_speak", True)))
            wait = bool(body.get("wait", True))
            if not text:
                self._send_json(400, {"error": "empty text"})
                return
            request_ids = self.headers.get_all("X-Starlight-Request-ID", [])
            request_id = None
            if request_ids:
                if len(request_ids)!=1 or not _valid_chat_id(request_ids[0]):
                    self._send_json(400, {"error":"Invalid chat request ID."})
                    return
                request_id=request_ids[0]
                accepted=_CHAT_RECEIPTS.reserve(request_id)
                if accepted!="accepted":
                    self._send_json(409 if accepted=="duplicate" else 503,
                        {"error":"Chat request ID already used; inspect its result." if accepted=="duplicate" else
                         "Chat receipt storage is unavailable; no command was started." if accepted=="unavailable" else
                         "Chat result cache is full; no command was started.","request_id":request_id})
                    return
            # Identity (GOAL.md E): resolve who is speaking. Local text box =
            # Starlight's own machine; remote callers may pass source/uid.
            speaker = "starlight"
            try:
                from identity import identify
                speaker = identify(body.get("source", "local"), body.get("uid", ""))
            except Exception:
                pass
            # Heartbeat: any interaction resets her idle clock (GOAL.md M)
            try:
                PIPELINE.heartbeat.note_activity()
            except Exception:
                pass

            control_request=voice_controls.parse(text)
            label="[wake lock]" if (control_request or {}).get("action")=="wake_lock" else text[:80]
            log_event("ChatText", {"text": label, "persona": persona, "speak": speak, "speaker": speaker})

            # A status-only question must not take over the active task's
            # model or TTS lease. This is a read-only conversational control,
            # never a shortcut for executing arbitrary user requests.
            if speaker=="starlight" and not control_request and not _assistant_sleeping():
                from brain.conversation_feedback import active_status
                status=active_status(persona,text)
                if status is not None:
                    response=status["text"]
                    payload={"status":"ok","persona":persona,"response":response,
                             "agent":{"outcome":"completed","tool_calls":0,"status_only":True,
                                      "active_task":status},"latency":0.0}
                    log_event("ReplyText",{"text":response,"sentences":1,"status_only":True})
                    if request_id:
                        payload["request_id"]=request_id
                        _CHAT_RECEIPTS.finish(request_id,200,payload)
                    self._send_json(200,payload)
                    return

            # PERF FIX (2026-08-17): text-chat turns also block on the VRAM
            # voice-swap if the persona's voice isn't resident. Kick off the
            # preload NOW so it overlaps LLM generation instead of the reply.
            if speak and not control_request and not wake_lock.speech_blocked() and not _assistant_sleeping():
                try:
                    PIPELINE._predictive_preload_voice(persona)
                except Exception as e:
                    logger.warning(f"[PERF] chat preload failed: {e}")

            def _run_chat():
                try:
                    from voice_loop import VoiceLoop
                    loop = VoiceLoop()
                    result = loop.process_command(
                        np.zeros(1600, dtype=np.int16),  # no audio — typed text
                        persona,
                        pipeline=PIPELINE,
                        pre_transcript=text,
                        text_input=True,
                        speak=speak,
                        # SPEAKER IDENTITY (2026-08-18): thread the resolved
                        # identity so remote strangers get the cold overlay,
                        # not love/affection (Starlight-only devotion).
                        speaker=speaker,
                        # Text box: return as soon as the reply is GENERATED so
                        # the UI prints it while she speaks — don't block on
                        # playback end (that made voice finish before the text
                        # appeared on screen).
                        wait_for_playback=False,
                    )
                    log_event("VoiceLoopComplete", {
                        "transcript": result.get("transcript", "")[:300],
                        "response": result.get("response", "")[:600],
                        "latency": result.get("total_latency", 0),
                        "stage_ms": result.get("stage_ms", {}),
                        "text_input": True,
                        "aborted": bool(result.get("aborted", False)),
                        "error": result.get("error"),
                    })
                    return result
                except Exception as e:
                    logger.error(f"Chat turn failed: {e}", exc_info=True)
                    log_event("VoiceLoopError", {"error": str(e)})
                    return {"error": str(e)}

            def _run_and_record():
                result = _run_chat()
                if result.get("error"):
                    code, payload = 500, {"status":"error","error":result["error"]}
                else:
                    code, payload = 200, {
                        "status": "ok",
                        "persona": result.get("persona", persona),
                        "voice": result.get("voice"),
                        "response": result.get("response", ""),
                        "intent": result.get("intent"),
                        "agent": result.get("agent"),
                        "fast_reply": bool(result.get("fast_reply")),
                        "wake_only_ack": bool(result.get("wake_only_ack")),
                        "latency": result.get("total_latency", 0),
                    }
                if request_id:
                    payload["request_id"]=request_id
                    _CHAT_RECEIPTS.finish(request_id,code,payload)
                return code,payload

            if wait:
                code,payload = _run_and_record()
                self._send_json(code,payload)
            else:
                try:
                    threading.Thread(target=_run_and_record, daemon=True).start()
                except Exception:
                    payload={"status":"error","error":"Chat worker could not be started."}
                    if request_id:_CHAT_RECEIPTS.finish(request_id,500,payload)
                    self._send_json(500,payload)
                    return
                self._send_json(202, {"status": "accepted", "persona": persona,
                                      **({"request_id":request_id} if request_id else {})})

        else:
            self._send_json(404, {"error": f"unknown path: {path}"})


def _apply_mic_config(body):
    """Separate durable explicit mute from temporary fenced panel ownership."""
    changed = {}
    if "mic_muted" in body or "mic_user_muted" in body:
        _mic_lease_watchdog()
        owner = (body.get("owner") or body.get("mic_owner")
                 or "unknown")
        with _MIC_LOCK:
            _prev = CONFIG.get("mic_muted")
            if "mic_user_muted" in body:
                CONFIG["mic_user_muted"] = bool(body["mic_user_muted"])
                changed["mic_user_muted"] = CONFIG["mic_user_muted"]
                # Retire a legacy manual UI lease, never an active ASR lab.
                legacy = _MIC_GRANTS.pop("tui4", None)
                if legacy is not None:
                    MIC_LEASE.release(legacy)
            if "mic_muted" in body:
                if bool(body["mic_muted"]):
                    # Acquire or renew the transient owner.
                    grant = _MIC_GRANTS.get(owner)
                    if grant is None or not MIC_LEASE.heartbeat(grant):
                        grant = MIC_LEASE.acquire(owner, preempt=True)
                        if grant is not None:
                            _MIC_GRANTS[owner] = grant
                else:
                    # A stale panel cannot release a newer holder.
                    grant = _MIC_GRANTS.pop(owner, None)
                    if grant is not None and not MIC_LEASE.release(grant):
                        logger.info("[MIC] stale release ignored owner=%s", owner)
            # Lease mutation, cached state and acknowledgement form one
            # transaction; a newer request must not be overwritten afterward.
            _lease_owner = MIC_LEASE.owner()
            _cur = _lease_owner or ("user" if CONFIG.get("mic_user_muted", False) else None)
            CONFIG["mic_muted"] = _cur is not None
            CONFIG["mic_muted_owner"] = _cur
            CONFIG["mic_muted_by"] = _cur
            CONFIG["mic_muted_at"] = time.time() if _cur else 0.0
            changed["mic_muted"] = CONFIG["mic_muted"]
            changed["mic_muted_owner"] = CONFIG["mic_muted_owner"]
            if "mic_user_muted" in body or CONFIG.get("mic_user_muted",False):
                changed["mic_lease_owner"] = _lease_owner
        if _prev != changed["mic_muted"]:
            logger.info("[MIC] muted=%s owner=%s",
                        changed["mic_muted"], changed["mic_muted_owner"])
        # Repeated acquisition must also release an orphaned stream.
        # Never open a stream on unmute; FireRed speech onset owns it.
        if CONFIG["mic_muted"]:
            try:
                _release = getattr(PIPELINE, "live_asr", None) or getattr(_PIPELINE, "live_asr", None)
                if _release is not None and _release.active:
                    logger.info("[MIC] ASR slot release -> %s", _release.stop())
            except Exception as _re:
                logger.warning("[MIC] ASR slot handoff failed: %s", _re)
    return changed


def _warm_selected_tts(pipeline):
    """Warm the same persona the running microphone pipeline will use."""
    from voice_loop import PERSONA_VOICES, tts_mode_off, tts_preload
    from brain import activity, self_control
    if (tts_mode_off() or self_control.sleeping() or pipeline.post_wake
            or pipeline.barge_in.is_playing or pipeline.cmd_buf.is_recording
            or activity.snapshot().get("active")):
        return {"status":"deferred"}
    # last_wake_persona is initialized from the persisted preference, and
    # live persona changes update it. Do not use an obsolete CONFIG key.
    from persona_preference import preferred_persona
    persona=pipeline.last_wake_persona or preferred_persona() or "moonlight"
    voice=PERSONA_VOICES.get(persona)
    if not voice:
        return {"status":"deferred_unknown_persona"}
    return tts_preload(voice)


def _memory_consolidation_busy() -> bool:
    """Sleep-time consolidation only runs when the live voice path is idle."""
    try:
        from brain import activity, frontend
        pipeline = globals().get("_PIPELINE") or globals().get("PIPELINE")
        if (wake_lock.locked() or not power_modes.enabled("llm") or power_modes.manager().transitioning
                or pipeline is None or not frontend._pipeline_idle(pipeline)
                or activity.active_tasks() or frontend.foreground_busy()):
            return True
        return bool(CAPTIONS.status().get("active"))
    except Exception:
        return True


def _start_memory_consolidator() -> None:
    try:
        import memory_consolidator
        thread = memory_consolidator.start_background(
            busy_fn=_memory_consolidation_busy)
        if thread is not None:
            logger.info("[MEMORY] hybrid sleep consolidator watcher started")
    except Exception as e:
        logger.warning(f"[MEMORY] could not start consolidator: {e}")


def main():
    global PIPELINE
    import runtime_settings
    import voice_loop as _voice_runtime
    try:
        _saved_settings = runtime_settings.load()
        runtime_settings.bootstrap_config(CONFIG, _saved_settings)
        runtime_settings.apply_module_flags(_saved_settings, voice_module=_voice_runtime)
        CONFIG["settings_error"] = None
    except (runtime_settings.StorageError, runtime_settings.ValidationError):
        _saved_settings = {}
        CONFIG["settings_error"] = "Saved runtime settings could not be loaded; check the settings report."
        logger.error(CONFIG["settings_error"])
    # Restore an explicit user mute before capture or ASR can start.
    if CONFIG.get("mic_user_muted", False):
        CONFIG.update(mic_muted=True, mic_muted_owner="user",
                      mic_muted_by="user", mic_muted_at=time.time())
    PIPELINE = VoicePipeline()

    # CAPTURE-FREEZE WATCHDOG (2026-09-01): the PortAudio blocking read can
    # wedge silently (observed 3h+ frozen mic, service 'active', UI bars dead,
    # zero exceptions anywhere). The audio thread blocks inside stream.read()
    # forever; systemd sees a healthy process. This watchdog polls chunk
    # staleness (mic_capture.last_chunk_age_s) and does a clean service
    # restart — the only proven-safe recovery (in-place PortAudio stream
    # re-negotiation SIGABRTs the process; restart takes ~10-20s and
    # conversation memory persists via JSONL).
    def _capture_watchdog():
        import subprocess
        while True:
            time.sleep(5)
            try:
                cap = PIPELINE.capture
                if not getattr(cap, "running", False):
                    continue
                age = cap.last_chunk_age_s()
                if not cap.native_aec_healthy():
                    logger.error("[CAPTURE-WD] native AEC graph disconnected; restarting capture owner")
                    log_event("NativeAECDisconnected",{"age_s":round(age,1)})
                    subprocess.run(["systemctl","--user","restart","starlight-voice-loop.service"],timeout=30)
                    return
                if age > 10.0:
                    logger.error(
                        f"[CAPTURE-WD] mic frozen {age:.0f}s — restarting voice-loop")
                    log_event("MicFrozenRestart", {"age_s": round(age, 1)})
                    subprocess.run(
                        ["systemctl", "--user", "restart",
                         "starlight-voice-loop.service"],
                        timeout=30)
                    return  # this process is being replaced
            except Exception as e:
                logger.debug(f"[CAPTURE-WD] error: {e}")

    threading.Thread(target=_capture_watchdog, daemon=True,
                     name="capture-wd").start()


    # Learn the vault at startup (GOAL.md A) — build the fast recall index
    # in a background thread so it never delays the voice loop coming up.
    try:
        import threading as _th

        def _learn_vault():
            try:
                import vault_index
                vault_index._ensure_loaded()
                s = vault_index.stats()
                logger.info(f"[VAULT] startup learning done: {s['entries']} notes indexed")
            except Exception as e:
                logger.warning(f"[VAULT] startup learning failed: {e}")

        _th.Thread(target=_learn_vault, daemon=True, name="vault-learn").start()
    except Exception as e:
        logger.warning(f"[VAULT] could not start vault learning: {e}")

    # Managed data-collection pipeline (GOAL.md A) — auto-collect every 30 min
    # in the background: mine Starlight's profile, refresh the index, commit
    # the vault. Runs quietly; failures are logged, never crash the loop.
    try:
        import threading as _th2

        def _auto_collect():
            time.sleep(120)  # let startup settle first
            while True:
                try:
                    import data_pipeline
                    s = data_pipeline.run_pipeline(commit=False)
                    logger.info(f"[PIPELINE] auto-collect ok={s['all_ok']} "
                                f"({s['duration_s']}s)")
                except Exception as e:
                    logger.warning(f"[PIPELINE] auto-collect failed: {e}")
                time.sleep(1800)  # every 30 minutes

        _th2.Thread(target=_auto_collect, daemon=True, name="auto-collect").start()
    except Exception as e:
        logger.warning(f"[PIPELINE] could not start auto-collect: {e}")

    # CLI modes
    if "--test-mic" in sys.argv:
        # Just test mic capture — read chunks in a loop
        duration = 10
        for i, arg in enumerate(sys.argv):
            if arg == "--seconds" and i + 1 < len(sys.argv):
                try:
                    duration = int(sys.argv[i + 1])
                except ValueError:
                    logger.warning(f"bad --seconds {sys.argv[i + 1]!r}, using 10")
        logger.info(f"=== MIC TEST MODE ({duration}s) ===")
        PIPELINE.capture.start()
        logger.info(f"Capturing for {duration} seconds... speak now!")
        start = time.time()
        chunk_count = 0
        while time.time() - start < duration:
            try:
                chunk, rms = PIPELINE.capture.read_chunk()
                chunk_count += 1
                elapsed = time.time() - start
                if chunk_count % 50 == 0 or rms > 0.05:
                    logger.info(
                        f"  [{elapsed:5.1f}s] chunk#{chunk_count} "
                        f"rms={rms:.4f} peak={PIPELINE.capture.peak_meter:.4f}"
                    )
            except Exception as e:
                logger.error(f"  read_chunk error: {e}")
                time.sleep(0.01)
        stats = PIPELINE.capture.stats()
        logger.info(f"Chunks read: {chunk_count}")
        logger.info(f"Stats: {json.dumps(stats, indent=2)}")
        PIPELINE.capture.stop()
        return

    if "--test-vad" in sys.argv:
        # Mic + VAD only — read chunks and run VAD in loop
        duration = 15
        for i, arg in enumerate(sys.argv):
            if arg == "--seconds" and i + 1 < len(sys.argv):
                try:
                    duration = int(sys.argv[i + 1])
                except (TypeError, ValueError):
                    logger.warning(f"bad --seconds {sys.argv[i + 1]!r}, using 15")
        logger.info(f"=== VAD TEST MODE ({duration}s) ===")
        PIPELINE.capture.start()
        logger.info(f"Listening for {duration} seconds... speak and pause...")
        start = time.time()
        chunk_count = 0
        while time.time() - start < duration:
            try:
                chunk, rms = PIPELINE.capture.read_chunk()
                chunk_count += 1
                PIPELINE.vad_gate.process_chunk(chunk.astype(np.float32) / 32768.0)
                vad_state = PIPELINE.vad.feed(
                    PIPELINE.vad_gate.in_speech,
                    PIPELINE.vad_gate.last_prob)["is_speech"]
                if vad_state or chunk_count % 50 == 0:
                    elapsed = time.time() - start
                    logger.info(
                        f"  [{elapsed:5.1f}s] chunk#{chunk_count} "
                        f"rms={rms:.4f} vad={'SPEECH' if vad_state else 'silence'}"
                    )
            except Exception as e:
                logger.error(f"  VAD loop error: {e}")
                time.sleep(0.01)
        logger.info(f"VAD stats: {json.dumps(PIPELINE.vad.stats(), indent=2)}")
        PIPELINE.capture.stop()
        return

    # Full pipeline
    PIPELINE.start()

    # Start HTTP debug server (threaded: a blocking /chat turn must not
    # freeze the TUI's /stats polling)
    port = 8760

    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True

    server = ThreadingHTTPServer(("127.0.0.1", port), DebugHandler)
    logger.info(f"Debug server on http://127.0.0.1:{port}")
    logger.info("Endpoints: /health /stats /events /debug/wake /tts/playing /thinking")
    logger.info("POST: /tts/playing /transcript /wake/test /chat")

    # COLD-START WARMUP (2026-09-12): first LLM call after boot cost 4.1s
    # (CUDA context + prompt compile), first TTS synth ~2.5s. Pay it here, in
    # the background, so the user's first real turn is warm (~0.04s LLM).
    def _warmup():
        if wake_lock.locked() or not power_modes.enabled("tts") and not power_modes.enabled("llm"):
            return
        try:
            from brain import provider
            # Warm only the selected bundled model. External endpoints
            # receive no unsolicited inference or old model identifiers.
            if power_modes.enabled("llm") and _get_llm_mode_safe()=="local":
                selected=provider.configured("local")
                if selected.bundled:
                    selected.request([{"role":"user","content":"hi"}],[],False,4,timeout=60)
        except Exception as e:
            logger.debug(f"[WARMUP] llm: {e}")
        if wake_lock.speech_blocked():
            return
        try:
            from tts_runtime import sync_streaming
            CONFIG["tts_stream"] = sync_streaming(_saved_settings.get("tts_stream"))
        except Exception as e:
            import voice_loop as _vl
            CONFIG["tts_stream"] = bool(_vl.TTS_STREAM_ENABLED)
            logger.debug(f"[WARMUP] TTS streaming state: {e}")
        try:
            result = _warm_selected_tts(PIPELINE)
            logger.debug("[WARMUP] selected TTS persona: %s",
                         result.get("status", "ok" if result.get("ok") else "unconfirmed"))
        except Exception as e:
            logger.debug(f"[WARMUP] tts: {e}")
        _start_memory_consolidator()
    threading.Thread(target=_warmup, daemon=True, name="warmup").start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        PIPELINE.stop()
        server.shutdown()


if __name__ == "__main__":
    main()
