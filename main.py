#!/usr/bin/env python3
"""Starlight Engine — unified AI voice runtime."""
import asyncio
import signal
import sys
import logging
from pathlib import Path

# Setup logging FIRST
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(Path.home() / ".hermes" / "starlight" / "engine.log"),
    ],
)
log = logging.getLogger("starlight")


async def main():
    log.info("🌙 Starlight Engine booting...")

    # 1. Load config (master.yaml toggles + providers)
    from core.toggles import load_toggles
    config = load_toggles()
    log.info(f"Config loaded: tts_provider={config.get('tts', {}).get('provider', 'gpt_sovits_opt')}")

    # 2. Init event bus — the nervous system
    from core.event_bus import EventBus
    bus = EventBus()
    log.info("EventBus initialized")

    # 3. Init toggle manager — hot-reload without restart
    from core.toggles import ToggleManager
    toggles = ToggleManager(config, bus)
    log.info("ToggleManager initialized")

    # 4. Start watchdog (background task — pings services, auto-restarts)
    from core.watchdog import start_watchdog, stop_watchdog
    watchdog_task = asyncio.create_task(start_watchdog())
    log.info("Watchdog started")

    # 5. Init TTS factory with FP16 + fallback logic
    from engines.tts.adapter import TTSFactory
    tts = TTSFactory(config, bus)
    await tts.initialize()
    log.info("TTS factory initialized (FP16 ready)")

    # 6. Start voice loop — the HEART of the engine
    from core.voice_loop import VoiceLoop
    voice_loop = VoiceLoop(bus, config, tts)
    voice_task = asyncio.create_task(voice_loop.run())
    log.info("Voice loop started")

    # 7. Start API server (background, :8771 REST + WebSocket)
    from api.server import start_api
    api_task = asyncio.create_task(start_api(bus, config, toggles))
    log.info("API server started on :8771")

    # 7. Graceful shutdown
    stop = asyncio.Event()
    def _shutdown(sig):
        log.info(f"Received {sig.name}, shutting down...")
        stop.set()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_event_loop().add_signal_handler(sig, _shutdown, sig)

    log.info("🌙 Starlight Engine is ALIVE")
    await stop.wait()

    # Cleanup
    voice_task.cancel()
    watchdog_task.cancel()
    api_task.cancel()
    stop_watchdog()
    log.info("🌙 Starlight Engine stopped")


if __name__ == "__main__":
    # CLI entry: support subcommands via cli/ module
    if len(sys.argv) > 1 and sys.argv[1] in ("switchboard", "status", "health",
                                             "tts-say", "llm-chat", "metrics",
                                             "start", "stop", "restart", "restart-failed",
                                             "enable", "disable",
                                             "logs", "fix", "watch"):
        import sys
        import os
        # Ensure project root is in sys.path
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from cli.switchboard import main as cli_main
        cli_main()
    else:
        asyncio.run(main())