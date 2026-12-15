#!/usr/bin/env python3
"""Live end-to-end pipeline test.

Starts the full VoicePipeline (mic → AEC → VAD → wake → buffer) and prints
real-time status every 2s with timestamps. Events print as they fire.

Usage:
    python test_pipeline_live.py              # 30s default
    python test_pipeline_live.py --seconds 60 # 60s

Expected flow:
    1. Pipeline starts, mic capture active
    2. Say "Moonlight" → WakeDetected(moonlight)
    3. Say a command → CommandReady with audio
    4. Say "Zero Two" → WakeDetected(zero_two)
"""
import os, sys, time, json, threading

os.environ["PYTHONPATH"] = ""
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import numpy as np
import logging

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("live")

from main import VoicePipeline, EVENT_LOG


def run_test(duration=30):
    logger.info("=" * 60)
    logger.info("  PRE-ASR PIPELINE — LIVE TEST")
    logger.info("=" * 60)
    logger.info(f"Duration: {duration}s")
    logger.info("Say 'Moonlight' or 'Zero Two' to trigger wake detection")
    logger.info("")

    pipeline = VoicePipeline()

    # Init modules (same as pipeline.start() but without HTTP server)
    # VADEngine is now a pure timing machine over the FireRed gate (its own
    # model was removed 2026-10-18) — nothing to load.
    logger.info(f"[INIT] VAD loaded: {pipeline.vad.stats()['loaded']}")

    logger.info("[INIT] Loading wake word models...")
    pipeline.wake.load_models()
    logger.info(f"[INIT] Wake mode: {pipeline.wake._mode}")
    logger.info(f"[INIT] Wake models: {list(pipeline.wake.models.keys())}")
    logger.info(f"[INIT] Wake threshold: {pipeline.wake.threshold}, consecutive: {pipeline.wake.consecutive_frames}")

    logger.info("[INIT] Loading speaker verifier...")
    pipeline.verifier.load()
    logger.info(f"[INIT] Verifier enabled: {pipeline.verifier._enabled}")

    logger.info("[INIT] Starting mic capture...")
    pipeline.capture.start()
    pipeline.running = True

    # Start pipeline thread
    t = threading.Thread(target=pipeline._loop, daemon=True)
    t.start()
    logger.info("[INIT] Pipeline thread started")

    logger.info("")
    logger.info("=" * 60)
    logger.info("  🎙️  LISTENING — speak now!")
    logger.info("=" * 60)
    logger.info("")

    start_time = time.time()
    last_event_count = 0
    last_status_time = -10  # print first status immediately

    while time.time() - start_time < duration:
        elapsed = time.time() - start_time

        # Print new events
        new_events = EVENT_LOG[last_event_count:]
        for evt in new_events:
            t_rel = evt["timestamp"] - start_time
            name = evt["event"]
            data = evt["data"]
            if name == "WakeDetected":
                persona = data.get("persona", "?")
                conf = data.get("confidence", 0)
                logger.info(f"  [{t_rel:6.2f}s] 🎯 WakeDetected({persona}) conf={conf:.2f} ✅")
            elif name == "SilenceDetected":
                logger.info(f"  [{t_rel:6.2f}s] 🤫 SilenceDetected dur={data.get('duration', 0):.1f}s")
            elif name == "CommandReady":
                dur = data.get("duration", 0)
                samples = data.get("samples", 0)
                logger.info(f"  [{t_rel:6.2f}s] 📦 CommandReady dur={dur:.1f}s samples={samples} ✅")
            elif name == "SpeakerVerified":
                score = data.get("score", 0)
                logger.info(f"  [{t_rel:6.2f}s] ✅ SpeakerVerified score={score:.3f}")
            elif name == "SpeakerRejected":
                score = data.get("score", 0)
                logger.info(f"  [{t_rel:6.2f}s] ❌ SpeakerRejected score={score:.3f}")
            elif name == "UserInterrupted":
                logger.info(f"  [{t_rel:6.2f}s] ⚡ UserInterrupted (barge-in)")
            elif name == "ASRReady":
                logger.info(f"  [{t_rel:6.2f}s] 📤 ASRReady dur={data.get('audio_duration', 0):.1f}s")
            elif name == "SpeechDetected":
                logger.info(f"  [{t_rel:6.2f}s] 🗣️ SpeechDetected conf={data.get('confidence', 0):.2f}")
            else:
                logger.info(f"  [{t_rel:6.2f}s] {name}: {json.dumps(data)}")
            last_event_count += 1

        # Periodic status every 2s
        if elapsed - last_status_time >= 2.0:
            rms = pipeline.capture.rms_meter
            vad = pipeline.vad.stats()
            wake = pipeline.wake.stats()
            buf = pipeline.cmd_buf.stats()
            vad_state = "SPEECH" if vad.get("is_speaking") else "silence"
            ml_score = wake.get("last_scores", {}).get("moonlight", 0)
            zt_score = wake.get("last_scores", {}).get("zero_two", 0)
            buf_len = wake.get("buffer_len", 0)
            buf_state = "recording" if buf.get("recording") else "idle"
            logger.info(
                f"  [{elapsed:6.2f}s] RMS={rms:.3f} VAD={vad_state} "
                f"ML={ml_score:.2f} ZT={zt_score:.2f} buf={buf_state}({buf_len})"
            )
            last_status_time = elapsed

        time.sleep(0.05)

    # Summary
    logger.info("")
    logger.info("=" * 60)
    logger.info("  TEST COMPLETE")
    logger.info("=" * 60)
    events = EVENT_LOG[:]
    logger.info(f"Total events: {len(events)}")
    for evt in events:
        logger.info(f"  {evt['event']}: {json.dumps(evt['data'], default=str)}")

    pipeline.running = False
    pipeline.capture.stop()
    logger.info("Pipeline stopped.")


if __name__ == "__main__":
    duration = 30
    for i, arg in enumerate(sys.argv):
        if arg == "--seconds" and i + 1 < len(sys.argv):
            duration = int(sys.argv[i + 1])
    run_test(duration)
