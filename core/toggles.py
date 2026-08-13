#!/usr/bin/env python3
"""The Toggle Manager — Hot-reload config switches without engine restart.

This is the central nervous system for runtime reconfiguration.
When a toggle is flipped (via API, CLI, or TUI), the manager:
1. Updates the in-memory config
2. Notifies all subscribed components via the Event Bus
3. Triggers hot-reload hooks in affected modules (ASR, TTS, LLM providers)
4. Persists the change to master.yaml so it survives restarts
"""

import asyncio
import json
import logging
import os
from typing import Any, Callable, Dict, List, Optional

from core.event_bus import get_bus, ToggleChange

logger = logging.getLogger("starlight.toggles")

# In-memory toggle state (source of truth at runtime)
_toggles: Dict[str, Any] = {}

# Hot-reload hooks: toggle_key -> list of async callables
_reload_hooks: Dict[str, List[Callable[[Any], None]]] = {}

# Persistent config path — resolved relative to this module
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config", "master.yaml")


def load_toggles() -> Dict[str, Any]:
    """Load toggles from master.yaml at startup (called explicitly from main.py)."""
    global _toggles
    try:
        with open(CONFIG_PATH, "r") as f:
            import yaml
            config = yaml.safe_load(f)
        _toggles = config.get("toggles", {})
        logger.info(f"Loaded toggles from {CONFIG_PATH}: {_toggles}")
    except FileNotFoundError:
        _toggles = {}
        logger.warning(f"Config not found at {CONFIG_PATH}, using defaults")
    return _toggles


def save_toggles() -> None:
    """Persist current in-memory toggles back to master.yaml."""
    global _toggles
    try:
        import yaml
        # Read full config, replace toggles, write back
        with open(CONFIG_PATH, "r") as f:
            config = yaml.safe_load(f)
        config["toggles"] = _toggles
        with open(CONFIG_PATH, "w") as f:
            yaml.dump(config, f, default_flow_style=False)
        logger.info(f"Saved toggles to {CONFIG_PATH}: {_toggles}")
    except Exception as e:
        logger.error(f"Failed to save toggles: {e}")


def get_toggle(key: str, default: Any = None) -> Any:
    """Read a toggle value."""
    return _toggles.get(key, default)


def set_toggle(key: str, value: Any, source: str = "cli") -> None:
    """Write a toggle value and broadcast change."""
    global _toggles
    old_value = _toggles.get(key)
    _toggles[key] = value
    logger.info(f"Toggle {key}: {old_value} -> {value} (source={source})")

    # Persist immediately
    save_toggles()

    # Publish event so other components can react
    from core.event_bus import get_bus as _get_bus
    _bus = _get_bus()
    asyncio.get_event_loop().create_task(
        _bus.publish(ToggleChange(key=key, value=value, source=source))
    )

    # Run hot-reload hooks
    for hook in _reload_hooks.get(key, []):
        try:
            if asyncio.iscoroutinefunction(hook):
                asyncio.get_event_loop().create_task(hook(value))
            else:
                hook(value)
        except Exception as e:
            logger.error(f"Toggle hook error for {key}: {e}")


def on_toggle(key: str, hook: Callable[[Any], None]) -> None:
    """Register a hot-reload hook for a toggle key."""
    asyncio.get_event_loop().run_until_complete(_async_on_toggle(key, hook))


    async def _async_on_toggle(key: str, hook: Callable[[Any], None]) -> None:
        if key not in _reload_hooks:
            _reload_hooks[key] = []
        _reload_hooks[key].append(hook)


# ---- API-ready helper ----

def get_all_toggles() -> Dict[str, Any]:
    """Return the full current toggle state (for API responses)."""
    return dict(_toggles)


# ---- Do NOT call load_toggles() at module level ----
# It must be called from main.py after the event loop is running.
# If this file is imported before the loop exists, load_toggles() will fail.