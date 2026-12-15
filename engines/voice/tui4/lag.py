"""The TUI process's own event-loop stall monitor (one per process).

A blocked TUI loop cannot answer the ASR websocket's pings — the client then
declares "keepalive ping timeout" and the session dies with 1011 while the
server was healthy. This monitor attributes the stall to THIS process and,
after 5 s, dumps every thread's stack to a log file (stderr is the UI).

    app.on_mount -> lag.MONITOR.start()      (skipped under TUI4_FROZEN)
    health / doctor -> lag.MONITOR.stats.snapshot()
"""
from __future__ import annotations

import os
from pathlib import Path

from ..loop_lag import LoopLagMonitor

_dump_file = None
try:
    _state = Path(os.path.expanduser("~/.local/state/starlight"))
    _state.mkdir(parents=True, exist_ok=True)
    _dump_file = open(_state / "tui_loop_lag.log", "a", buffering=1)
except OSError:
    pass

MONITOR = LoopLagMonitor(
    name="tui",
    warn_ms=200.0,
    dump_stack_after_s=5.0,
    dump_file=_dump_file,
)
