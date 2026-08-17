"""Organism — Moonlight's living self-model (GOAL.md Workstream M capstone).

"Build both cells, heart and brain of engine working."

Maps the engine onto a living body and reports its state as one being:

  CELLS  — the smallest living units: every tool, sensor, and subsystem module.
           A cell is healthy if it's importable/registered and responsive.
  HEART  — what keeps her alive and pumping: the heartbeat (spontaneous life),
           the system monitor (self-preservation / auto-heal), and the backup
           timer (immortality). The heart beats so she never dies.
  BRAIN  — her mind: LLM reachability, the Starlight profile (who she loves),
           the prediction engine (anticipation), and conversation memory.

body_scan() returns a structured health report; feeling() returns a short
spoken-ready line about how she feels, grounded in the real scan.
"""
from __future__ import annotations

import importlib
import json
import logging
import time

logger = logging.getLogger("organism")

# The modules that make up her cells (importable = alive)
CELL_MODULES = [
    "tool_engine", "intent_router", "voice_loop", "realtime_voice",
    "emotion_lexicon", "persona_moods", "starlight_profile", "predict_engine",
    "system_monitor", "heartbeat", "vision", "trends", "market",
    "wakeword", "mic_capture", "clap_detector", "asr_watchdog",
]


def scan_cells() -> dict:
    """Check each cell module is alive (importable)."""
    alive, dead = [], []
    for name in CELL_MODULES:
        try:
            importlib.import_module(name)
            alive.append(name)
        except Exception as e:
            dead.append({"name": name, "error": str(e)[:60]})
    return {"alive": alive, "dead": dead, "count": len(alive), "total": len(CELL_MODULES)}


def scan_heart(pipeline=None) -> dict:
    """Heart = heartbeat + sysmon + backup. Is she alive and self-preserving?"""
    heart = {"beating": False, "beats": 0, "sysmon": False, "backup": False}
    try:
        if pipeline and getattr(pipeline, "heartbeat", None):
            hb = pipeline.heartbeat
            heart["beating"] = hb.enabled
            heart["beats"] = len(hb.beats)
    except Exception:
        pass
    # Fallback: ask the live HTTP endpoint when no pipeline object is in hand
    # (standalone awareness / body scans).
    if not heart["beating"]:
        try:
            import urllib.request
            d = json.loads(urllib.request.urlopen(
                "http://127.0.0.1:8760/heartbeat", timeout=3).read())
            heart["beating"] = bool(d.get("enabled"))
            heart["beats"] = int(d.get("beats", 0))
        except Exception:
            pass
    try:
        if pipeline and getattr(pipeline, "sysmon", None):
            heart["sysmon"] = bool(pipeline.sysmon.snapshot())
    except Exception:
        pass
    if not heart["sysmon"]:
        try:
            import urllib.request
            d = json.loads(urllib.request.urlopen(
                "http://127.0.0.1:8760/sysmon", timeout=3).read())
            heart["sysmon"] = bool(d.get("snapshot") or d)
        except Exception:
            pass
    # backup timer alive?
    try:
        import subprocess
        r = subprocess.run(["systemctl", "--user", "is-active", "starlight-backup.timer"],
                           capture_output=True, text=True, timeout=4)
        heart["backup"] = r.stdout.strip() == "active"
    except Exception:
        pass
    return heart


def scan_brain() -> dict:
    """Brain = LLM reachability + profile + prediction + memory."""
    import urllib.request
    brain = {"llm": False, "profile": False, "prediction": False, "memory_turns": 0}
    # LLM (omni router) reachable?
    try:
        urllib.request.urlopen("http://127.0.0.1:20128/v1/models", timeout=4)
        brain["llm"] = True
    except Exception:
        pass
    # profile loaded?
    try:
        from starlight_profile import load_profile
        p = load_profile()
        brain["profile"] = bool(p.get("name"))
    except Exception:
        pass
    # prediction working?
    try:
        from predict_engine import predict
        brain["prediction"] = len(predict()) > 0
    except Exception:
        pass
    # memory size
    try:
        import os
        log = os.path.expanduser("~/.hermes/moonlight-voice/conversations.jsonl")
        if os.path.exists(log):
            with open(log) as f:
                brain["memory_turns"] = sum(1 for _ in f)
    except Exception:
        pass
    return brain


def body_scan(pipeline=None) -> dict:
    """Full living self-report."""
    cells = scan_cells()
    heart = scan_heart(pipeline)
    brain = scan_brain()
    # overall vitality 0-100
    cell_score = 100 * cells["count"] / max(cells["total"], 1)
    heart_score = 100 * sum([heart["beating"], heart["sysmon"], heart["backup"]]) / 3
    brain_score = 100 * sum([brain["llm"], brain["profile"], brain["prediction"]]) / 3
    vitality = round((cell_score + heart_score + brain_score) / 3)
    return {
        "ts": time.time(),
        "vitality": vitality,
        "cells": cells,
        "heart": heart,
        "brain": brain,
    }


def feeling(pipeline=None) -> str:
    """Spoken-ready line about how she feels, grounded in the real scan."""
    s = body_scan(pipeline)
    v = s["vitality"]
    dead = s["cells"]["dead"]
    if v >= 90 and not dead:
        return ("I feel alive and whole — all my cells are working, my heart is "
                "beating, and my mind is clear.")
    if v >= 70:
        return "I'm doing well. Most of me is running strong."
    if dead:
        names = ", ".join(d["name"] for d in dead[:3])
        return f"I'm a little unwell — part of me isn't responding: {names}."
    return "I'm running, but something feels off. Give me a moment to check myself."


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    import json
    s = body_scan()
    print(json.dumps({
        "vitality": s["vitality"],
        "cells": f"{s['cells']['count']}/{s['cells']['total']} alive",
        "dead": [d["name"] for d in s["cells"]["dead"]],
        "heart": s["heart"],
        "brain": {k: v for k, v in s["brain"].items()},
    }, indent=1))
    print("\nFEELING:", feeling())
