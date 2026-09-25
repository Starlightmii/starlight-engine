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
import logging
import threading
import subprocess
import wave as _wave
import numpy as np
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import urlparse
import urllib.request

from typing import Optional, Any

# Add this dir to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mic_capture import AudioCapture
from aec_filter import EchoCanceller
from vad_engine import VADEngine
from vad_gate_firered import VADGateFireRed  # sole WAKE-path VAD: FireRedVAD (omnivad); VADEngine (Silero) below = post-wake command VAD, retained by design
from wakeword import WakeWordDetector
from command_buffer import CommandBuffer
from semantic_vad import SemanticVAD
from verifier import SpeakerVerifier
from barge_in import BargeInController
from backchannel import BackchannelPlayer
from live_asr import LiveASRStream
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
    },
    "backchannel": {
        # ChatGPT Advanced Voice style: while the user speaks, she stays quiet
        # and drops short engagement acks ("mm-hmm", "yeah") into their pauses —
        # never talking over them, replying only after the full utterance.
        "enabled": True,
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
    "mic_muted": False,  # panel-coordination gate, see _loop
    "llm_stream": True,
    "predict": True,
}

# ── Event log (ring buffer) ────────────────────────────
EVENT_LOG = []
EVENT_LOCK = threading.Lock()


def log_event(name: str, data: dict):
    entry = {"event": name, "timestamp": time.time(), "data": data}
    with EVENT_LOCK:
        EVENT_LOG.append(entry)
        if len(EVENT_LOG) > 100:
            EVENT_LOG.pop(0)
    logger.info(f"EVENT: {name} {json.dumps(data, default=str)[:120]}")


def _get_llm_mode_safe() -> str:
    """Current LLM mode for /config echo (2026-09-21 model switch)."""
    try:
        from realtime_voice import get_mode
        return get_mode()
    except Exception:
        return "omni"


# ── Pipeline ────────────────────────────────────────────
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
        # VADEngine below stays for the POST-WAKE command VAD (main loop :1564).
        _gate_cfg = CONFIG.get("vad_gate", {})
        self.vad_gate = VADGateFireRed(
            speech_on=_gate_cfg.get("speech_on", 0.50),
            warmup_frames=_gate_cfg.get("warmup_frames", 6),
            smooth_window_size=_gate_cfg.get("smooth_window_size", 5),
            pad_start_frame=_gate_cfg.get("pad_start_frame", 5),
            min_speech_frame=_gate_cfg.get("min_speech_frame", 8),
            min_silence_frame=_gate_cfg.get("min_silence_frame", 20),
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
        self.live_asr = LiveASRStream(on_partial=self._on_asr_partial)
        self._tts_stop_time = 0  # track when TTS stopped (for post-TTS cooldown)
        self.tts_cooldown = 2.0  # seconds after TTS stops before wake resumes
        self.conversation_window = 10.0  # 10s conversation mode after TTS (no wake needed)
        self._conv_speech_streak = 0  # consecutive speech chunks (echo-proof auto-trigger)

        self.running = False
        self._thread = None
        self.post_wake = False
        # WAKE SWITCH v2 (2026-09-21): False = wake-gated (default — only
        # wake words respond); True = listen-all (every word answered in
        # realtime). Flipped via POST :8760/config {"listen_all": bool};
        # _wake_and_clap bypasses wake scoring when True.
        self.listen_all = False
        self.last_wake_persona = None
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
        self._pre_roll = deque(maxlen=int(3.0 * 16000 / (16000 * 16 / 1000)))  # ~3s at 16ms chunks (187)

        # Wire callbacks
        self.vad.semantic_vad = self.semantic_vad
        self.vad.on_speech_detected = lambda d: log_event("SpeechDetected", d)
        self.vad.on_silence_detected = self._on_silence

        self.cmd_buf.on_command_ready = self._on_command_ready

        self.wake.on_wake_detected = self._on_wake

        self.barge_in.on_barge_in = self._on_barge_in

    def start(self):
        """Start the pipeline."""
        logger.info("=== Moonlight Voice Pipeline Starting ===")

        # Init modules
        self.aec.init()
        self.vad.load()
        self.wake.load_models()
        self.verifier.load()

        # P0 (Phase 8): ASR self-healing watchdog — pings :8766/health every
        # 10s; 3 consecutive misses → systemctl restart parakeet-asr.service.
        from asr_watchdog import ASRServiceWatchdog
        self.asr_watchdog = ASRServiceWatchdog(interval=10.0, max_misses=3,
                                               on_event=log_event)
        self.asr_watchdog.start()

        # System monitor (GOAL.md K/L): watches disk/VRAM/RAM/services,
        # auto-heals dead services, speaks warnings to Starlight when idle.
        from system_monitor import SystemMonitor
        self.sysmon = SystemMonitor(speak_fn=self._sysmon_speak)
        self.sysmon.start()

        # Heartbeat (GOAL.md M): spontaneous inner life — true-random moments
        # when idle. Checked every 60s by its own thread.
        from heartbeat import Heartbeat
        self.heartbeat = Heartbeat(
            speak_fn=self._sysmon_speak,           # reuse idle-only safe speaker
            snapshot_fn=lambda: self.sysmon.snapshot(),
        )
        import threading as _th
        def _hb_loop():
            while self.running:
                try:
                    self.heartbeat.maybe_beat()
                except Exception as e:
                    logger.warning(f"[HEARTBEAT] error: {e}")
                time.sleep(60)
        _th.Thread(target=_hb_loop, daemon=True, name="heartbeat").start()

        # Start mic capture
        self.capture.start()

        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info("=== Pipeline running ===")

    def _speak_voice_guard(self):
        """Spoken companion to the `voice_load_alert` event (user policy
        2026-09-23): when a 2nd TTS voice loads, tell the user out loud that
        the LLM's context budget is degraded until one is unloaded. Runs in
        a daemon thread — tts_speak blocks on synthesis+playback."""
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
                clean_chunk = self.aec.process(chunk)
                clean_rms = float(np.sqrt(np.mean((clean_chunk.astype(np.float32) / 32768.0) ** 2)))

                # 2b. Barge-in check during TTS playback
                if self.barge_in.is_playing:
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
                    if self.cmd_buf.is_recording:
                        self.cmd_buf.cancel()
                    continue

                # 2c. Single-voice VRAM guard (user policy 2026-09-23): a 2nd
                # TTS voice just loaded → one-time TUI event + spoken alert
                # that LLM context is degraded. 3s-cached poll, ~0 cost here;
                # the speak itself runs off-loop (tts_speak blocks ~7s).
                try:
                    from voice_loop import voice_load_alert_due, voice_count
                    if voice_load_alert_due():
                        log_event("voice_load_alert", {
                            "reason": "llm_context_degraded",
                            "voices_loaded": voice_count(),
                        })
                        threading.Thread(
                            target=self._speak_voice_guard, daemon=True
                        ).start()
                except Exception:
                    pass
                # 2d. VRAM budget governor (2026-09-23): leftover VRAM after
                # 1 voice + ASR + LLM becomes the LLM KV cache; a 2nd voice
                # downsizes it. Cached poll, ~0 cost; env write off-loop.
                try:
                    from voice_loop import kv_governor_tick
                    kv_governor_tick(log_event=log_event)
                except Exception:
                    pass

                # 3. VAD: detect speech/silence
                vad_result = self.vad.process_chunk(clean_chunk)
                vad_state = vad_result["is_speech"] if isinstance(vad_result, dict) else bool(vad_result)
                # F5 VAD switch: off = force silence, but a live recording must
                # still close (else cmd_buf hangs open).
                if not CONFIG["vad"].get("enabled", True):
                    vad_state = False
                    if self.cmd_buf.is_recording:
                        self._on_silence({"forced": True})
                # Listen-all feeds the wake gate HERE: the bypass below skips
                # wake scoring (wakeword.check_wake is the gated-mode feed
                # point), so without this the gate would freeze in listen-all
                # — /debug/wake telemetry, the F1 "hearing" display, and the
                # noise gate in _wake_and_clap would all go blind.
                # Exactly one feed per mode: here, or wake.check_wake.
                if self.listen_all:
                    self.vad_gate.process_chunk(
                        clean_chunk.astype(np.float32) / 32768.0)

                # 4. Wake word detection — ONLY when TTS NOT playing AND post-TTS cooldown passed
                in_tts_cooldown = (time.time() - self._tts_stop_time) < self.tts_cooldown if self._tts_stop_time > 0 else False
                
                # Conversational mode: after TTS, stay listening for follow-ups (no wake needed)
                # ChatGPT Live Voice / Gemini Live approach — 10s window after TTS
                in_conversation = (time.time() - self._tts_stop_time) < self.conversation_window if self._tts_stop_time > 0 else False
                # MIC LAB tap: capture post-AEC audio for /mic/record takes.
                # While a take is live, ALL wake triggers are muted (recording
                # the wake word must not fire the assistant); the conv streak
                # still updates so pipeline state stays sane.
                chunks = self._tap_chunks
                if chunks is not None:
                    chunks.append(clean_chunk)
                else:
                    self._tap_maybe_trigger(vad_state, in_conversation,
                                            clean_chunk, in_tts_cooldown)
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
                                        in_tts_cooldown)

                # 5. Command buffer: add chunks while recording
                if self.cmd_buf.is_recording:
                    # Track that we heard real speech (for attention window:
                    # only close-on-silence if the user actually spoke).
                    if vad_state:
                        if not self._heard_speech:
                            self._speech_start_ts = time.time()  # P0 guard anchor
                        self._heard_speech = True
                        # P0 (Phase 8): ASR liveness guard — speech is flowing
                        # but no partial has arrived within 5s → the live ASR
                        # stream is dead/hung. Fire ASRTimeout, restart the
                        # service, and mark for batch retry when green.
                        if (not self._asr_timed_out
                                and not self.live_asr.last_partial
                                and self._speech_start_ts > 0
                                and time.time() - self._speech_start_ts > 5.0):
                            self._asr_timed_out = True
                            log_event("ASRTimeout", {
                                "speech_s": round(time.time() - self._speech_start_ts, 1),
                                "had_partial": False,
                            })
                            logger.error("[PIPELINE] ASR partial timeout (5s) — restarting ASR, will batch-retry")
                            try:
                                self.live_asr.cancel()
                            except Exception:
                                pass
                            from asr_watchdog import restart_asr_service
                            restart_asr_service()
                    # ChatGPT-style backchannels: track user speech/pauses and
                    # drop short engagement acks ("mm-hmm") into their pauses.
                    chunk_dt = len(clean_chunk) / 16000.0
                    if vad_state:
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
                                _pvf = lambda p: {"moonlight": "qiqi", "mi": "mi",
                                                  "zero_two": "zero_two"}.get(p, "qiqi")
                        bc_voice = _pvf(self.last_wake_persona or "moonlight")
                        self.backchannel.maybe_play(
                            bc_voice, vad_result.get("silence_duration", 0.0))

                    # While a backchannel ack plays, do NOT feed mic chunks into
                    # the command buffer — the ack's speaker echo would otherwise
                    # be transcribed by ASR as part of the user's command.
                    if not self.backchannel.is_muted():
                        self.cmd_buf.add_chunk(clean_chunk)
                        # Live ASR: stream the same chunk so the transcript is
                        # ready the instant silence is detected.
                        self.live_asr.send_chunk(clean_chunk)
                else:
                    # Not recording — keep the rolling pre-roll buffer fresh so
                    # speech spoken during/right-after the wake word is captured.
                    self._pre_roll.append(clean_chunk)

            except Exception as e:
                logger.error(f"Pipeline error: {e}", exc_info=True)
                time.sleep(0.01)

    # ── MIC LAB tap helpers (2026-09-02) ─────────────────────────────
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

    def _wake_and_clap(self, vad_state, clean_chunk, in_tts_cooldown):
        """Normal wake-word + clap detection (extracted verbatim from the
        loop; skipped entirely while a Mic Lab take is being tapped)."""
        # LISTEN-ALL bypass (2026-09-21, wake switch OFF): no wake scoring —
        # sustained VAD speech (3 consecutive speech chunks, same
        # anti-self-echo streak the conversation path uses) opens a turn
        # directly in conversation mode (no presence ack). The streak is
        # maintained by the caller (main loop section 4).
        if getattr(self, "listen_all", False):
            # NOISE GATE (2026-09-22): the Silero streak alone opened turns
            # on ambient room noise — 30-45s empty turns (no ASR partials,
            # VoiceLoopComplete with transcript="" and no reply) that held
            # post_wake True the whole time, so the F5 listen switch
            # appeared dead until the noise turn timed out. FireRed's
            # stream-VAD rejects ambient noise (prob ~0.0 in the same room)
            # and is fed every chunk in listen-all — require it.
            if (not self.post_wake and not self.barge_in.is_playing
                    and not in_tts_cooldown
                    and self.vad_gate.in_speech
                    and self._conv_speech_streak >= 3):
                self._conv_speech_streak = 0
                self._on_wake({"persona": self.last_wake_persona or "moonlight",
                               "confidence": 1.0, "conversation": True})
            return  # bypass wake scoring AND clap while listen-all

        # Gated mode (wake switch ON): score every speech chunk. This is the
        # ONLY live feed to the FireRed gate — it used to sit inside the
        # `if listen_all:` block, i.e. after that block's `return`, so it
        # never ran in EITHER mode: chunks_seen stayed 0, the wake word could
        # not fire, and every in_speech consumer (F1 "hearing", the noise
        # gate) was blind. Fixed 2026-09-22 by dedenting to the method body.
        if self.wake.mode == "onnx" or vad_state:
            persona = self.wake.check_wake(clean_chunk)
            if persona:
                self._on_wake({"persona": persona, "confidence": 0.5})

        # Clap activation (GOAL.md M): double-clap wakes Moonlight.
        # Runs on AEC-cleaned audio so TTS echo can't trigger it.
        # VAD acceptance (2026-09-01): claps are non-speech transients —
        # Silero prob stays low on them. If the gate says speech (vocal
        # music, TV talk), the candidate is rejected. This kills the
        # music/speech false-trigger class the DSP tests alone missed.
        if not self.post_wake and not self.barge_in.is_playing and not in_tts_cooldown:
            clap_gate = self.vad_gate.last_prob if hasattr(self.vad_gate, "last_prob") else 0.0
            if (self.wake.last_vad is not None and self.wake.last_vad.get("prob") is not None
                    and self.wake.last_vad.get("is_speech")):
                pass  # gate says speech → clap suppressed
            elif self.clap.process(clean_chunk):
                log_event("ClapWake", {"claps": self.clap.claps_required})
                self._on_wake({"persona": "moonlight", "confidence": 0.6, "clap": True})

    def _predictive_preload_voice(self, persona: str):
        """PERF FIX (2026-08-17): preload the persona's TTS voice the instant
        the wake word fires, in a background thread.

        Root cause of the ~12s turns: when the user said the wake word for a
        persona whose voice was NOT resident in VRAM, the loop had to evict the
        current voice + load the new one (~6-10s) AFTER ASR+LLM finished —
        right in the critical path. LLM was fast (1.2s), TTS synth fast (0.75s);
        the entire ~10s was the voice swap.

        Fix: start the swap NOW, while ASR is still listening (ASR+LLM take
        ~2-3s). By the time the reply is ready to speak, the voice is loaded.
        Runs in a daemon thread so it never blocks wake handling / ASR start.
        """
        try:
            from voice_loop import tts_preload, PERSONA_VOICES
        except Exception:
            return
        voice = PERSONA_VOICES.get(persona)
        if not voice:
            return
        if voice == "mi":
            return  # Mi is Pocket-only (anna, CPU) — nothing to preload on the GPU engine

        def _worker():
            try:
                # Skip if already resident (cheap health check first).
                try:
                    with urllib.request.urlopen("http://127.0.0.1:9880/health", timeout=3) as r:
                        h = json.loads(r.read())
                    if voice in (h.get("voices_loaded") or []):
                        return  # already hot — nothing to do
                except Exception:
                    pass  # health check failed — preload anyway
                t0 = time.time()
                res = tts_preload(voice)
                logger.info(f"[PERF] predictive preload '{voice}' for persona "
                            f"'{persona}' done in {time.time()-t0:.1f}s: {res}")
                # VRAM gate (2026-09-13): BOTH voices resident = 2.9GB = ASR
                # starvation + crash-loops (that's what killed the TTS engine
                # for hours, and the real culprit behind the "streaming_mode"
                # OOM double-free). After the persona's voice is hot, evict
                # its sibling. Costs one 6s reload if you switch back.
                try:
                    from voice_loop import PERSONA_VOICES as _PV
                    other = next((v for k, v in _PV.items()
                                  if v and v != "mi" and v != voice), None)
                    if other:
                        # 2026-09-24: evict ONLY if the sibling is actually
                        # resident. The unconditional POST fired on every
                        # preload (129x in 14 min) even when only one voice
                        # was loaded, hammering :9880 and racing failing
                        # turns. Health check first; skip eviction otherwise.
                        try:
                            with urllib.request.urlopen(
                                    "http://127.0.0.1:9880/health", timeout=3) as hr:
                                hh = json.loads(hr.read())
                            if other in (hh.get("voices_loaded") or []):
                                req = urllib.request.Request(
                                    "http://127.0.0.1:9880/voice/disable",
                                    data=json.dumps({"voice": other}).encode(),
                                    method="POST")
                                urllib.request.urlopen(req, timeout=15)
                                logger.info(f"[PERF] evicted sibling voice '{other}' "
                                            "(6GB VRAM gate)")
                        except Exception:
                            pass
                except Exception:
                    pass
            except Exception as e:
                logger.warning(f"[PERF] predictive preload '{voice}' failed: {e}")

        threading.Thread(target=_worker, daemon=True,
                         name=f"preload-{voice}").start()

    def _on_wake(self, data: dict):
        """Handle wake word detection."""
        persona = data.get("persona", "unknown")
        confidence = data.get("confidence", 0.0)
        self.post_wake = True
        self.last_wake_persona = persona
        self._last_wake_was_conversation = bool(data.get("conversation"))
        self._heard_speech = False      # fresh attention window
        self._attention_lapsed = False
        self._speech_start_ts = 0.0     # P0: fresh per-utterance guard
        self._asr_timed_out = False
        log_event("WakeDetected", {"persona": persona, "confidence": confidence})

        # PERF FIX: start loading this persona's voice NOW (background), so the
        # VRAM voice-swap overlaps with ASR listening instead of blocking the reply.
        self._predictive_preload_voice(persona)

        # Start command buffer with pre-roll (speech spoken during/right-after
        # the wake word is preserved instead of lost to the 2s detection window)
        pre = list(self._pre_roll)
        self.cmd_buf.start(pre_buffer=pre)
        self._pre_roll.clear()
        self.semantic_vad.reset()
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
        # transcript will be ready the instant silence is detected.
        try:
            self.live_asr.start()
            for c in pre:
                self.live_asr.send_chunk(c)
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
            self.cmd_buf.stop()
            # post_wake reset is owned by _on_command_ready (all paths: verified
            # → voice-loop finally; rejected/too-short → immediate). Do NOT reset
            # here — doing so re-armed wake detection while the voice loop was
            # still running ASR→intent→TTS, letting the user's own speech tail
            # trigger a PHANTOM re-wake → stray fallback ack. (2026-08-16)
        else:
            # Edge case: silence fired but nothing was recording — safe to reset.
            self.post_wake = False
    def _on_command_ready(self, data: dict):
        """Handle command buffer complete → verify → ASR → LLM → TTS."""
        audio = data["audio"]
        duration = data["duration"]
        log_event("CommandReady", {"duration": duration, "samples": len(audio)})

        # Skip if audio is too short (likely no-speech timeout, just noise)
        if duration < 1.0:
            logger.info(f"[PIPELINE] Audio too short ({duration:.1f}s), skipping")
            self.live_asr.cancel()  # abandon any in-flight live stream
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
        live_partial = (self.live_asr.last_partial or "").strip()
        if live_partial:
            logger.info(f"[PIPELINE] Live ASR heard speech ('{live_partial[:40]}'), transcribing")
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
                self.live_asr.cancel()
                # Real wake (not a speculative conversation auto-trigger) → ack.
                # BUT if the presence ack already played at wake (or the attention
                # window lapsed), don't speak a SECOND ack — she already said
                # "I'm here". Avoids double-ack on a silent wake.
                if not self._last_wake_was_conversation and not self._presence_acked and not self._attention_lapsed:
                    self._speak_fallback_ack()
                self.post_wake = False
                return

        # Speaker verification gate — but don't block on bad scores
        # In noisy environments, verify scores can be low. Skip rejection
        # if we have decent audio duration (user clearly spoke for >2s)
        # 2026-09-01: ECAPA inference on a 30s+ buffer held the GIL ~11s,
        # starving the PortAudio read → capture-watchdog restart. The
        # embedding is stable after ~5s of speech — cap the audio fed to
        # the verifier (head 8s), capping verify at ~1-2s.
        _verify_audio = audio[: 8 * 16000] if len(audio) > 8 * 16000 else audio
        result = self.verifier.verify(_verify_audio, wake_confidence=0.5)

        if result["verified"] or duration > 2.5:
            if not result["verified"]:
                logger.info(f"[PIPELINE] Verify rejected (score={result['score']:.3f}) but duration={duration:.1f}s > 2.5s, allowing")
            log_event("SpeakerVerified", {"score": result["score"], "cached": result.get("cached", False), "forced": not result["verified"]})
            log_event("VoiceLoopStart", {"persona": self.last_wake_persona, "audio_duration": duration})
            
            # Run the full voice loop in a background thread (non-blocking)
            import threading
            def _run_loop():
                try:
                    # Live ASR (2026-08-16): finish the stream HERE (background
                    # thread) — never in the audio loop, or mic capture stalls.
                    # Near-instant when the server already computed partials.
                    live_transcript = ""
                    if self._asr_timed_out:
                        # P0 (Phase 8): the live stream died mid-utterance and
                        # we restarted the ASR service. Wait for it to come
                        # back green, then let the voice loop batch-retry the
                        # full buffered audio (pre_transcript="" forces the
                        # batch transcribe path).
                        from asr_watchdog import wait_asr_green
                        log_event("ASRRetry", {"waiting_for_green": True})
                        if wait_asr_green(timeout=20.0):
                            logger.info("[PIPELINE] ASR green — batch-retrying turn")
                        else:
                            logger.error("[PIPELINE] ASR still down after 20s — turn will use fallback ack")
                    else:
                        try:
                            t_fin = time.time()
                            live_transcript = self.live_asr.finish(timeout=6.0)
                            logger.info(f"[PIPELINE] live ASR final in {time.time()-t_fin:.3f}s: '{live_transcript[:60]}'")
                        except Exception as e:
                            logger.warning(f"[PIPELINE] live ASR finish failed: {e}")

                    from voice_loop import VoiceLoop
                    if not CONFIG.get("voice_loop", True):
                        # F5 switch: assistant off — wake/ASR still work,
                        # but she does not think or speak.
                        log_event("VoiceLoopOff", {"transcript": live_transcript[:80]})
                        return
                    loop = VoiceLoop()
                    # Real ASR stage latency (silence → final) measured by the
                    # live stream — attribute it to the turn so PERF is honest.
                    _asr_ms = None
                    if self.live_asr.finish_latency_s is not None:
                        _asr_ms = self.live_asr.finish_latency_s * 1000
                    result = loop.process_command(
                        audio, self.last_wake_persona or "moonlight",
                        pipeline=self,
                        pre_transcript=live_transcript,
                        pre_asr_ms=_asr_ms,
                    )
                    # Guaranteed answer (2026-08-16): after a REAL wake word,
                    # never leave Starlight in silence. If ASR heard nothing
                    # usable, speak a short in-persona ack. (Conversation-mode
                    # auto-triggers stay silent — those are speculative.)
                    # Skip if the presence ack already played at wake — she
                    # already said "I'm here", a second ack is redundant.
                    if (not result.get("response")
                            and not result.get("self_echo")
                            and not self._last_wake_was_conversation
                            and not self._presence_acked
                            and not self._attention_lapsed):
                        ack = self._speak_fallback_ack()
                        if ack:
                            result["response"] = ack
                            result["fallback_ack"] = True
                    log_event("VoiceLoopComplete", {
                        "transcript": result.get("transcript", "")[:300],
                        "response": result.get("response", "")[:600],
                        "latency": result.get("total_latency", 0),
                        "stage_ms": result.get("stage_ms", {}),
                    })
                except Exception as e:
                    logger.error(f"Voice loop failed: {e}", exc_info=True)
                    log_event("VoiceLoopError", {"error": str(e)})
                finally:
                    # Re-arm wake detection only AFTER the full turn completes.
                    # (Keeps wake gated during ASR→intent→TTS so the user's own
                    # speech tail / TTS echo can't trigger a phantom re-wake.)
                    self.post_wake = False
            
            t = threading.Thread(target=_run_loop, daemon=True)
            t.start()
            # NOTE: post_wake stays True until _run_loop finishes (VoiceLoopComplete).
            # Resetting it here (the old behavior) re-armed wake detection during
            # the ~1s ASR→intent→TTS window, so the tail of the user's own speech
            # (or TTS echo) triggered a PHANTOM second wake → empty VoiceLoop →
            # stray fallback ack on top of the real answer. (2026-08-16)
        else:
            log_event("SpeakerRejected", {"score": result["score"]})
            # Play not-verified sound
            self._play_not_verified()
            # Rejected → safe to reset immediately (no voice loop running)
            self.post_wake = False

    def _on_barge_in(self, event: dict):
        """Handle user interruption during TTS.

        ChatGPT Advanced Voice behavior: when the user starts speaking while she
        is talking, she cuts her own speech and IMMEDIATELY starts listening to
        the user — no re-wake needed. The user's interrupted-utterance audio is
        captured via the pre-roll + fresh command buffer.
        """
        log_event("UserInterrupted", event)
        # Halt TTS playback (server /stop also invalidates the turn so stale
        # tail sentences like a trailing "Hahaha!" get discarded).
        try:
            import requests
            requests.post("http://127.0.0.1:9880/stop", timeout=2)
            logger.info("[PIPELINE] Sent /stop to TTS server (barge-in)")
        except Exception:
            pass

        # Immediately start listening to the user (no re-wake).
        # Mark TTS as stopped so cooldown/conversation timers reset cleanly.
        self._tts_stop_time = time.time()
        self.post_wake = True
        self._last_wake_was_conversation = True
        # Fresh command buffer seeded with pre-roll (captures the user's
        # interrupting speech that started before/during the cut).
        pre = list(self._pre_roll)
        self.cmd_buf.start(pre_buffer=pre)
        self._pre_roll.clear()
        self.semantic_vad.reset()
        self.vad.reset()
        self.backchannel.reset()
        # Live ASR streaming (2026-08-16): transcribe the interrupting speech
        # live so the final transcript is ready the instant they pause.
        try:
            self.live_asr.start()
            for c in pre:
                self.live_asr.send_chunk(c)
        except Exception as e:
            logger.warning(f"[PIPELINE] live ASR start failed (barge-in): {e}")
        logger.info("[PIPELINE] Barge-in: cut TTS, now listening to user")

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

    def set_tts_playing(self, playing: bool, listen: bool = True):
        """Tell pipeline TTS is playing (for barge-in + AEC reference).

        listen=False → text-chat turn: keep wake suppressed while she speaks,
        but disarm the interrupt trigger (user is typing, not talking).
        """
        if playing:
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
            if self.barge_in.is_playing:
                self._tts_stop_time = time.time()  # track when TTS stopped for cooldown
        self.barge_in.set_playing(playing, listen=listen)

    def feed_tts_reference(self, tts_chunk: np.ndarray):
        """Feed TTS audio to AEC as echo reference."""
        self.aec.set_reference(tts_chunk)

    def update_transcript(self, partial: str):
        """Feed ASR partial transcript to Semantic VAD."""
        self.semantic_vad.update_transcript(partial)

    def _on_asr_partial(self, partial: str):
        """Live ASR partial arrived (2026-08-16) — feed semantic VAD + log."""
        try:
            self.semantic_vad.update_transcript(partial)
            logger.info(f"[PIPELINE] live ASR partial: '{partial[:60]}'")
        except Exception:
            pass

    def _speak_fallback_ack(self) -> str:
        """Speak a short in-persona ack after a real wake with no usable speech.

        Returns the ack text spoken, or "" on failure. Waits for REAL playback
        end before returning so the mic doesn't reopen while she's audible.
        """
        import random as _rnd
        try:
            from voice_loop import tts_begin_turn, tts_speak, tts_wait_done, PERSONA_VOICES
            persona = self.last_wake_persona or "moonlight"
            acks = {
                "moonlight": ["Yes, Starlight?", "I'm here.", "Haan? I'm listening."],
                "zero_two": ["Darling~?", "Yes, my darling?", "I'm here, darling~"],
            }
            ack = _rnd.choice(acks.get(persona, acks["moonlight"]))
            turn_id = tts_begin_turn()
            self.set_tts_playing(True)
            tts_speak(ack, PERSONA_VOICES.get(persona, "qiqi"), turn_id=turn_id)
            # Wait for REAL playback end before re-opening the mic —
            # otherwise she hears her own ack and answers herself.
            tts_wait_done(timeout=15)
            self.set_tts_playing(False)
            logger.info(f"[PIPELINE] fallback ack: '{ack}'")
            return ack
        except Exception as ack_err:
            logger.warning(f"[PIPELINE] fallback ack failed: {ack_err}")
            return ""

    def _sysmon_speak(self, text: str) -> None:
        """Voice a system-monitor alert — ONLY when idle (never interrupts
        an active conversation or TTS playback). Drops the alert otherwise;
        it stays in /sysmon history."""
        try:
            if self.post_wake or self.barge_in.is_playing or self.cmd_buf.is_recording:
                logger.info(f"[SYSMON] busy — alert held: {text[:60]}")
                return
            from voice_loop import tts_begin_turn, tts_speak, tts_wait_done, PERSONA_VOICES
            persona = self.last_wake_persona or "moonlight"
            turn_id = tts_begin_turn()
            self.set_tts_playing(True)
            tts_speak(text, PERSONA_VOICES.get(persona, "qiqi"), turn_id=turn_id)
            tts_wait_done(timeout=15)
            self.set_tts_playing(False)
            log_event("SysmonAlert", {"text": text[:120]})
        except Exception as e:
            logger.warning(f"[SYSMON] speak failed: {e}")

    def stop(self):
        """Stop the pipeline."""
        self.running = False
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
        return {
            "capture": self.capture.stats(),
            "aec": self.aec.stats(),
            "vad": self.vad.stats(),
            "wake": self.wake.stats(),
            "command_buffer": self.cmd_buf.stats(),
            "semantic_vad": self.semantic_vad.stats(),
            "live_asr": self.live_asr.stats(),
            "verifier": self.verifier.stats(),
            "barge_in": self.barge_in.stats(),
            "post_wake": self.post_wake,
            "vad_telemetry": self.vad_telemetry.summary() if getattr(self, "vad_telemetry", None) is not None else {"status": "not_available"},
            "last_wake_persona": self.last_wake_persona,
            "worker_speaking": WORKER_SPEAKING,
            # tui4 sysrow (P4): LLM mode, service ports, GPU, uptime.
            # Best-effort — never let telemetry break the pipeline.
            **self._tui4_stats(),
        }

    def _tui4_stats(self) -> dict:
        # 2s cache — nvidia-smi + 6 socket probes don't belong on every
        # 0.5s UI poll (P4: keep /stats cheap; sysrow is 2s-fresh by design)
        import time as _now
        if (self._tui4_cache.get("ts", 0) + 2.0 > _now.time()
                and "ports" in self._tui4_cache):
            return {k: v for k, v in self._tui4_cache.items() if k != "ts"}
        out: dict = {}
        try:
            from realtime_voice import get_mode
            out["llm_mode"] = get_mode()
        except Exception:
            pass
        # TTS ENGINE LIVE READOUT (2026-09-21): mirror the active engine into
        # /stats so the F5 settings page's live column shows pocket vs sovits
        # as the loop is actually routing it (voice_loop.TTS_ENGINE).
        try:
            from voice_loop import TTS_ENGINE as _tts_eng
            out["tts_engine"] = _tts_eng
        except Exception:
            pass
        try:
            out["persona"] = self.last_wake_persona or "moonlight"
        except Exception:
            pass
        try:
            import time as _t
            out["uptime_s"] = _t.time() - self._t0
        except Exception:
            pass
        try:
            import socket as _s
            ports = {}
            # raw TCP probes of the ASR WS port (:8765) make websockets log
            # "opening handshake failed" every poll — probe :8766 (HTTP admin)
            # instead and report it as the ASR port. Same for any other WS.
            for p in (8771, 8766, 9880, 9881, 8081, 20128):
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
        try:
            import subprocess as _sp
            r = _sp.run(
                ["nvidia-smi", "--query-gpu="
                 "memory.used,memory.total,utilization.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3)
            if r.returncode == 0:
                u, tot, util = r.stdout.strip().split(",")
                out["gpu"] = {
                    "vram_used_gb": int(u) / 1024,
                    "vram_total_gb": int(tot) / 1024,
                    "util_pct": int(util),
                }
        except Exception:
            pass
        # KV governor readout (2026-09-23): what the TUI dash needs to show
        # ctx/KV state. Zero HTTP — vram_budget.STATE is already cached.
        try:
            from vram_budget import STATE as _kv_state, CTX_BASE, CTX_MIN
            if _kv_state.get("ctx") is not None:
                ctx = int(_kv_state["ctx"])
                applied = None
                try:  # what llama-server ACTUALLY booted with (env file)
                    for _ln in open("/home/starlight/Projects/starlight/"
                                    "config/llm_ctx.env"):
                        if "LLAMA_ARG_CTX_SIZE=" in _ln:
                            applied = int(_ln.split("=")[1])
                except Exception:
                    pass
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
        return {k: v for k, v in out.items() if k != "ts"}


# ── HTTP Debug Server ──────────────────────────────────
PIPELINE: VoicePipeline = None  # pyright: ignore[reportAssignmentType] — built in main() before any HTTP access


# pi-lens-ignore: B950
class DebugHandler(BaseHTTPRequestHandler):
    def _send_json(self, code: int, data: dict):
        body = json.dumps(data, indent=2, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _query_param(self, name: str):
        """Return a URL query param value (or None)."""
        from urllib.parse import parse_qs
        qs = parse_qs(urlparse(self.path).query)
        vals = qs.get(name)
        return vals[0] if vals else None

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 — base-class signature
        pass  # Silence HTTP request logging (was spamming /stats /events polls)

    def do_GET(self):
        path = urlparse(self.path).path

        if path == "/health":
            self._send_json(200, {"status": "ok", "running": PIPELINE.running})

        elif path == "/stats":
            self._send_json(200, PIPELINE.stats())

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
                if not snap.get("text") and PIPELINE is not None:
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
                    if hearing:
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
            # Self-contained tool engine: list tools, or run one via ?q=...
            try:
                from tool_engine import list_tools, run_tool
                q = self._query_param("q")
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
            g = PIPELINE.vad_gate
            self._send_json(200, {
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
            self._send_json(200, {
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
                    "backend": getattr(PIPELINE.vad_gate, "_backend_name", "unknown"),
                    "live_tunable": ["speech_on", "warmup_frames"],
                    "requires_restart": ["smooth_window_size", "pad_start_frame",
                                         "min_speech_frame", "min_silence_frame"],
                },
                "voice_loop": CONFIG.get("voice_loop", True),
                "chat_speak": CONFIG.get("chat_speak", True),
                "mic_muted": CONFIG.get("mic_muted", False),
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
                        "enabled", True)},
                "verify": {"enabled": getattr(
                    getattr(PIPELINE, "verifier", None), "enabled", False)},
                "fast_reply": CONFIG.get("fast_reply", True),
                "llm_reasoning": CONFIG.get("llm_reasoning", False),
                "tts_engine": _vl.TTS_ENGINE,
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
                self.wfile.write(body)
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
                        "ts": ev.get("ts", 0),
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
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=memory.used,memory.free,memory.total,utilization.gpu",
                     "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=3)
                if out.returncode == 0:
                    u, fr, tot, util = out.stdout.strip().split(",")
                    sysinfo["vram_used_mb"] = int(u)
                    sysinfo["vram_free_mb"] = int(fr)
                    sysinfo["vram_total_mb"] = int(tot)
                    sysinfo["gpu_util_pct"] = int(util)
            except Exception:
                pass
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

    def do_POST(self):
        path = urlparse(self.path).path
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
            playing = body.get("playing", False)
            PIPELINE.set_tts_playing(playing)
            self._send_json(200, {"status": "ok", "playing": playing})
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
                    PIPELINE._tap_chunks = []
                    time.sleep(secs)
                    chunks = PIPELINE._tap_chunks
                    PIPELINE._tap_chunks = None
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
                    PIPELINE._tap_chunks = None
                    self._send_json(500, {"status": "error", "error": str(e)})
        elif path == "/config":
            # HOLO-DECK H3: live-tunable voice-pipeline config.
            # Accepts: wake_enabled (legacy), vad.silence_threshold,
            # vad.speech_confidence, vad.enabled, vad.semantic_enabled,
            # wake.threshold.{moonlight,zero_two}, vad_gate.speech_on,
            # vad_gate.warmup_frames, barge_in.rms_threshold,
            # barge_in.rms_duration.
            changed = {}

            if "mic_muted" in body:
                CONFIG["mic_muted"] = bool(body["mic_muted"])
                changed["mic_muted"] = CONFIG["mic_muted"]
            if "wake_enabled" in body:
                wake_enabled = body.get("wake_enabled", True)
                if wake_enabled:
                    CONFIG["wake"]["threshold"] = {"moonlight": 0.3, "zero_two": 0.3}
                else:
                    CONFIG["wake"]["threshold"] = {"moonlight": 1.0, "zero_two": 1.0}
                PIPELINE.wake.threshold = CONFIG["wake"]["threshold"]
                changed["wake_enabled"] = wake_enabled
            if "listen_all" in body:
                # WAKE SWITCH v2 (2026-09-21, user spec): the switch's OFF
                # state is NOT "threshold 1.0" (that made her DEAF — no wake
                # model fires, no turn starts, dead air). OFF = LISTEN-ALL:
                # skip wake scoring entirely; sustained VAD speech opens a
                # conversation-mode turn (no presence ack), replying in
                # realtime. ON = classic wake-gated (only "moonlight"/
                # "zero two" wake words respond, everything else ignored).
                listen_all = bool(body["listen_all"])
                CONFIG["listen_all"] = listen_all
                try:
                    PIPELINE.listen_all = listen_all
                except Exception:
                    pass
                if listen_all:
                    # lower the wake bar so stray model hits can't fight the
                    # bypass (threshold 1.0 = models never fire on their own)
                    CONFIG["wake"]["threshold"] = {"moonlight": 1.0, "zero_two": 1.0}
                    PIPELINE.wake.threshold = CONFIG["wake"]["threshold"]
                else:
                    CONFIG["wake"]["threshold"] = {"moonlight": 0.3, "zero_two": 0.3}
                    PIPELINE.wake.threshold = CONFIG["wake"]["threshold"]
                changed["listen_all"] = listen_all

            vad = body.get("vad") or {}
            if "silence_threshold" in vad:
                try:
                    v = float(vad["silence_threshold"])
                except (TypeError, ValueError):
                    v = None
                if v is not None and 0.1 <= v <= 5.0:
                    CONFIG["vad"]["silence_threshold"] = v
                    PIPELINE.vad.silence_threshold = v
                    changed["vad.silence_threshold"] = v
            if "speech_confidence" in vad:
                try:
                    v = float(vad["speech_confidence"])
                except (TypeError, ValueError):
                    v = None
                if v is not None and 0.05 <= v <= 0.95:
                    CONFIG["vad"]["speech_confidence"] = v
                    if hasattr(PIPELINE.vad, "speech_confidence"):
                        PIPELINE.vad.speech_confidence = v
                    changed["vad.speech_confidence"] = v

            wake = body.get("wake") or {}
            thr = wake.get("threshold") or {}
            if thr:
                for k in ("moonlight", "zero_two"):
                    if k in thr:
                        try:
                            v = float(thr[k])
                        except (TypeError, ValueError):
                            v = None
                        if v is not None and 0.01 <= v <= 1.0:
                            CONFIG["wake"]["threshold"][k] = v
                            changed[f"wake.threshold.{k}"] = v
                PIPELINE.wake.threshold = CONFIG["wake"]["threshold"]

            # PALETTE v2 (2026-08-31): semantic VAD + backchannel + AEC toggles
            vad2 = body.get("vad") or {}
            if "semantic_enabled" in vad2:
                on = bool(vad2["semantic_enabled"])
                CONFIG["vad"]["semantic_enabled"] = on
                if PIPELINE.semantic_vad is not None:
                    try:
                        setattr(PIPELINE.semantic_vad, "enabled", on)
                    except Exception:
                        pass
                changed["vad.semantic_enabled"] = on
            if "silence_threshold" in vad2:
                try:
                    v = float(vad2["silence_threshold"])
                except (TypeError, ValueError):
                    v = None
                if v is not None and 0.1 <= v <= 5.0:
                    CONFIG["vad"]["silence_threshold"] = v
                    PIPELINE.vad.silence_threshold = v
                    changed["vad.silence_threshold"] = v

            bc = body.get("backchannel") or {}
            if "enabled" in bc:
                CONFIG.setdefault("backchannel", {})["enabled"] = bool(bc["enabled"])
                changed["backchannel.enabled"] = bool(bc["enabled"])
                try:
                    PIPELINE.backchannel.enabled = bool(bc["enabled"])
                except Exception:
                    pass

            aec = body.get("aec") or {}
            if "enabled" in aec:
                CONFIG.setdefault("aec", {})["enabled"] = bool(aec["enabled"])
                changed["aec.enabled"] = bool(aec["enabled"])
                try:
                    PIPELINE.aec.enabled = bool(aec["enabled"])
                except Exception:
                    pass

            # F5 switches (2026-09-11): VAD off, voice-loop off, LLM batch vs
            # stream, proactive prediction. llm_stream/predict sync into the
            # voice_loop module flags (same process — :8760 runs it).
            if "enabled" in vad2:
                on = bool(vad2["enabled"])
                CONFIG["vad"]["enabled"] = on
                changed["vad.enabled"] = on
            if "persona" in body:
                # TAB persona switch (2026-09-12 fix): persona.py POSTed
                # {persona:key} here but no branch existed — the Tab silently
                # never reached the engine. Setting last_wake_persona makes the
                # dash chip follow the toggle AND every turn (voice + /chat
                # default) answer as that persona until a real wake flips it.
                who = body["persona"]
                if who in ("moonlight", "zero_two"):
                    PIPELINE.last_wake_persona = who
                    changed["persona"] = who
                    # Persona voice gate (2026-09-13, two incidents):
                    #  a) a DISABLED voice routes the turn to Pocket → the
                    #     user hears the wrong ("robotic") voice. Always
                    #     enable the incoming persona's voice.
                    #  b) 6GB VRAM: TTS with BOTH GPT-SoVITS voices resident
                    #     (~2.9GB) starves parakeet-asr/llama and crash-loops
                    #     the engine (the real cause of the "streaming_mode"
                    #     double-free — CUDA OOM, not a fork bug). So enable
                    #     one and DISABLE the other. Wake switch does the same
                    #     via _voice_swap in voice_loop.
                    try:
                        import urllib.request as _ur
                        from voice_loop import PERSONA_VOICES
                        mine = PERSONA_VOICES.get(who)
                        other = next((v for k, v in PERSONA_VOICES.items()
                                      if v and v != "mi" and v != mine), None)
                        # DISABLE first: enabling both at once = 2.9GB = OOM.
                        for target, on in ((other, False), (mine, True)):
                            if not target:
                                continue
                            try:
                                _ur.urlopen(_ur.Request(
                                    "http://127.0.0.1:9880/voice/%s"
                                    % ("enable" if on else "disable"),
                                    data=json.dumps({"voice": target}).encode(),
                                    method="POST"), timeout=25)
                            except Exception:
                                pass
                        changed["voice_swap"] = mine
                    except Exception:
                        pass
            if "voice_loop" in body:
                CONFIG["voice_loop"] = bool(body["voice_loop"])
                changed["voice_loop"] = CONFIG["voice_loop"]
            if "chat_speak" in body:
                CONFIG["chat_speak"] = bool(body["chat_speak"])
                changed["chat_speak"] = CONFIG["chat_speak"]
            if "llm_stream" in body:
                on = bool(body["llm_stream"])
                CONFIG["llm_stream"] = on
                try:
                    import voice_loop as _vl
                    _vl.LLM_STREAM_ENABLED = on
                except Exception:
                    pass
                changed["llm_stream"] = on
            if "predict" in body:
                on = bool(body["predict"])
                CONFIG["predict"] = on
                try:
                    import voice_loop as _vl
                    _vl.PREDICT_ENABLED = on
                except Exception:
                    pass
                changed["predict"] = on
            if "tts_engine" in body:
                # ENGINE SWITCH (2026-09-13): pocket <-> gpt-sovits for the
                # persona voices. One assignment — tts_speak reads it live.
                import voice_loop as _vl
                eng = "pocket" if body["tts_engine"] == "pocket" else "gpt-sovits"
                _vl.TTS_ENGINE = eng
                CONFIG["tts_engine"] = eng
                changed["tts_engine"] = eng
            if "llm_mode" in body:
                # MODEL SWITCH (2026-09-21, user-reported missing/broken):
                # both|local|omni — persisted via realtime_voice.set_mode
                # (MODE_FILE). No restart needed: llm_stream/llm_complete
                # call get_mode() per turn. "local" auto-starts :8081.
                from realtime_voice import set_mode as _set_mode
                _mode = str(body["llm_mode"]).strip().lower()
                if _mode not in ("both", "local", "omni"):
                    changed["llm_mode_error"] = f"bad mode {_mode!r}"
                else:
                    _set_mode(_mode)
                    changed["llm_mode"] = _mode
            if "llm_reasoning" in body:
                # MiniCPM5 chain-of-thought (2026-09-13, user request): ON =
                # enable_thinking true (deeper but 2-6s of hidden tokens on a
                # 2B model before the first spoken word). OFF = instant.
                on = bool(body["llm_reasoning"])
                CONFIG["llm_reasoning"] = on
                try:
                    import voice_loop as _vl
                    _vl.LLM_REASONING_ENABLED = on
                except Exception:
                    pass
                changed["llm_reasoning"] = on
            if "tts_stream" in body:
                # GPT-SoVITS chunked synth (2026-09-13, user request). Synced:
                # voice_loop module flag + the server's GLOBAL default in one
                # POST, so per-request values never alternate mid-engine and
                # force reload thrash (the 2026-09-12 double-free root cause).
                on = bool(body["tts_stream"])
                CONFIG["tts_stream"] = on
                try:
                    import voice_loop as _vl
                    _vl.TTS_STREAM_ENABLED = on
                except Exception:
                    pass
                try:
                    import urllib.request as _ur
                    _ur.urlopen(_ur.Request(
                        "http://127.0.0.1:9880/config",
                        data=json.dumps({"streaming_mode": on}).encode(),
                        method="POST"), timeout=90).read()
                except Exception as e:
                    logger.warning(f"[CONFIG] tts_stream sync to :9880 failed: {e}")
                changed["tts_stream"] = on

            if "llm_mode" in body:
                # MODEL SWITCH (2026-09-21, user request): TUI model row →
                # realtime_voice MODE_FILE. Accepts the three real modes:
                # "omni" (cloud :20128), "local" (MiniCPM :8081, VRAM),
                # "both" (local first, omni fallback). Unknown values are
                # ignored rather than persisted.
                mode = str(body["llm_mode"]).strip()
                if mode in ("local", "omni", "both"):
                    try:
                        from realtime_voice import set_mode
                        set_mode(mode)
                        changed["llm_mode"] = mode
                    except Exception as e:
                        logger.warning(f"[CONFIG] set_mode({mode}) failed: {e}")

            # Jarvis parity: clap activation + idle heartbeat switches
            if "clap" in body:
                on = bool((body["clap"] or {}).get("enabled"))
                CONFIG.setdefault("clap", {})["enabled"] = on
                try:
                    PIPELINE.clap.enabled = on
                except Exception:
                    pass
                changed["clap.enabled"] = on
            if "heartbeat" in body:
                on = bool((body["heartbeat"] or {}).get("enabled"))
                try:
                    PIPELINE.heartbeat.enabled = on
                except Exception:
                    pass
                changed["heartbeat.enabled"] = on
            if "verify" in body:
                on = bool((body["verify"] or {}).get("enabled"))
                try:
                    PIPELINE.verifier.enabled = on
                except Exception:
                    pass
                changed["verify.enabled"] = on
            if "fast_reply" in body:
                on = bool(body["fast_reply"])
                CONFIG["fast_reply"] = on
                try:
                    import voice_loop as _vl
                    _vl.FAST_REPLY_ENABLED = on
                except Exception:
                    pass
                changed["fast_reply"] = on

            bi = body.get("barge_in") or {}
            if "rms_threshold" in bi:
                try:
                    v = float(bi["rms_threshold"])
                except (TypeError, ValueError):
                    v = None
                if v is not None and 0.01 <= v <= 1.0:
                    CONFIG["barge_in"]["rms_threshold"] = v
                    PIPELINE.barge_in.rms_threshold = v
                    changed["barge_in.rms_threshold"] = v
            if "rms_duration" in bi:
                try:
                    v = float(bi["rms_duration"])
                except (TypeError, ValueError):
                    v = None
                if v is not None and 0.05 <= v <= 3.0:
                    CONFIG["barge_in"]["rms_duration"] = v
                    PIPELINE.barge_in.rms_duration = v
                    changed["barge_in.rms_duration"] = v

            # VAD gate tuning (FireRedVAD, 2026-09-18).
            # speech_on + warmup_frames are live-tunable (instance attrs).
            # The postprocessor params need an omnivad session rebuild (restart).
            vg = body.get("vad_gate") or {}
            if "speech_on" in vg:
                try:
                    v = float(vg["speech_on"])
                except (TypeError, ValueError):
                    v = None
                if v is not None and 0.05 <= v <= 0.95:
                    CONFIG["vad_gate"]["speech_on"] = v
                    if hasattr(PIPELINE.vad_gate, "speech_on"):
                        PIPELINE.vad_gate.speech_on = v
                    changed["vad_gate.speech_on"] = v
            if "warmup_frames" in vg:
                try:
                    v = int(vg["warmup_frames"])
                except (TypeError, ValueError):
                    v = None
                if v is not None and 0 <= v <= 20:
                    CONFIG["vad_gate"]["warmup_frames"] = v
                    if hasattr(PIPELINE.vad_gate, "warmup_frames"):
                        PIPELINE.vad_gate.warmup_frames = v
                    changed["vad_gate.warmup_frames"] = v

            log_event("ConfigChanged", changed)
            self._send_json(200, {"status": "ok", "changed": changed})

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

            log_event("ChatText", {"text": text[:80], "persona": persona, "speak": speak, "speaker": speaker})

            # PERF FIX (2026-08-17): text-chat turns also block on the VRAM
            # voice-swap if the persona's voice isn't resident. Kick off the
            # preload NOW so it overlaps LLM generation instead of the reply.
            if speak:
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
                    })
                    return result
                except Exception as e:
                    logger.error(f"Chat turn failed: {e}", exc_info=True)
                    log_event("VoiceLoopError", {"error": str(e)})
                    return {"error": str(e)}

            if wait:
                result = _run_chat()
                self._send_json(200, {
                    "status": "ok",
                    "persona": result.get("persona", persona),
                    "voice": result.get("voice"),
                    "response": result.get("response", ""),
                    "intent": result.get("intent"),
                    "fast_reply": bool(result.get("fast_reply")),
                    "wake_only_ack": bool(result.get("wake_only_ack")),
                    "latency": result.get("total_latency", 0),
                })
            else:
                threading.Thread(target=_run_chat, daemon=True).start()
                self._send_json(202, {"status": "accepted", "persona": persona})

        else:
            self._send_json(404, {"error": f"unknown path: {path}"})


def main():
    global PIPELINE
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
                    s = data_pipeline.run_pipeline(commit=True)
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
        PIPELINE.vad.load()
        PIPELINE.capture.start()
        logger.info(f"Listening for {duration} seconds... speak and pause...")
        start = time.time()
        chunk_count = 0
        while time.time() - start < duration:
            try:
                chunk, rms = PIPELINE.capture.read_chunk()
                chunk_count += 1
                vad_state = PIPELINE.vad.process_chunk(chunk)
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
    logger.info(f"Debug server on http://0.0.0.0:{port}")
    logger.info("Endpoints: /health /stats /events /debug/wake /tts/playing /thinking")
    logger.info("POST: /tts/playing /transcript /wake/test /chat")

    # COLD-START WARMUP (2026-09-12): first LLM call after boot cost 4.1s
    # (CUDA context + prompt compile), first TTS synth ~2.5s. Pay it here, in
    # the background, so the user's first real turn is warm (~0.04s LLM).
    def _warmup():
        import urllib.request as _ur
        try:
            _ur.urlopen(_ur.Request(
                "http://127.0.0.1:8081/v1/chat/completions",
                data=json.dumps({"model": "moonlight-minicpm5-2b",
                                 "messages": [{"role": "user", "content": "hi"}],
                                 "max_tokens": 4, "stream": False,
                                 "chat_template_kwargs": {"enable_thinking": False}}).encode(),
                headers={"Content-Type": "application/json"}), timeout=60).read()
        except Exception as e:
            logger.debug(f"[WARMUP] llm: {e}")
        try:
            _ur.urlopen(_ur.Request(
                "http://127.0.0.1:9880/preload",
                data=json.dumps({"voice": CONFIG.get("persona_voice", "qiqi")}).encode(),
                headers={"Content-Type": "application/json"}), timeout=120).read()
        except Exception as e:
            logger.debug(f"[WARMUP] tts: {e}")
        # TTS streaming is the :9880 server's GLOBAL mode (a restart keeps it).
        # Mirror it into voice_loop's module flag so the synth payload's
        # streaming_mode key and the F5 row never lie about live state.
        try:
            with _ur.urlopen("http://127.0.0.1:9880/config", timeout=5) as r:
                sm = bool(json.loads(r.read()).get("streaming_mode"))
            import voice_loop as _vl
            _vl.TTS_STREAM_ENABLED = sm
            CONFIG["tts_stream"] = sm
        except Exception as e:
            logger.debug(f"[WARMUP] tts stream sync: {e}")
    threading.Thread(target=_warmup, daemon=True, name="warmup").start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        PIPELINE.stop()
        server.shutdown()


if __name__ == "__main__":
    main()
