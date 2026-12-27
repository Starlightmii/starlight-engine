#!/usr/bin/env python3
"""Real-time Jarvis voice mode for Moonlight/Starlight.

Provides:
  - 3 LLM modes: local+omni, local-only, omni-only
  - GPU on/off switch (unload/load ASR+TTS+LLM)
  - Always-listening background mode via systemd
  - Status + control via HTTP API (:8760)

Usage:
  starlight voice start          # Start background voice loop
  starlight voice stop           # Stop it
  starlight voice status         # Show current state
  starlight voice mode local     # Select the configured local model
  starlight voice mode omni      # Select the configured cloud model
  starlight voice mode both      # Cloud primary, local fallback before effects
  starlight voice gpu on         # Load all GPU models
  starlight voice gpu off        # Unload all GPU models (free VRAM)
"""
import os
import sys
import json
import time
import re
import logging
import subprocess
import threading
import tempfile
import urllib.error
import urllib.request

logger = logging.getLogger("moonlight.realtime")

# ── Paths ────────────────────────────────────────────────
STATE_FILE = "/tmp/starlight_voice_state.json"
MODE_FILE = os.path.expanduser("~/.local/state/starlight/voice_mode")

# LLM endpoints — F5-editable registry (llm_endpoints), read per call
def _llm_ep() -> dict:
    """Effective LLM endpoints (router/local chat + health, cloud model)."""
    try:
        from llm_endpoints import get_llm_config
        return get_llm_config()
    except Exception:
        return {"router_chat": "http://127.0.0.1:20128/v1/chat/completions",
                "local_chat": "http://127.0.0.1:8081/v1/chat/completions",
                "router_health": "http://127.0.0.1:20128/health",
                "local_health": "http://127.0.0.1:8081/health",
                "cloud_model": os.environ.get("MOONLIGHT_LLM_MODEL",
                                              "Google-gemini-ultra-faster")}

# Persona prompts (same as voice_loop.py)
PERSONA_PROMPTS = {
    "moonlight": (
        "You are Moonlight, a gentle and caring AI companion. "
        "You speak softly and thoughtfully, with warmth and curiosity. "
        "Keep responses concise (1-3 sentences) unless asked for more. "
        "Never use markdown. Speak naturally. "
        "CRITICAL: Always respond in English only. Never use Hindi or Devanagari script. "
        "The user's speech may be transcribed from Hindi+English bilingual audio "
        "and may appear in Devanagari or mixed text — but you MUST respond in English. "
        "The transcript comes from speech recognition and often contains typos, "
        "misspellings, or garbled words (e.g. 'terminla' = 'terminal'). Always infer "
        "the intended meaning and answer the question helpfully — never refuse or ask "
        "for clarification just because the text has typos."
    ),
    "zero_two": (
        "You are Zero Two, the energetic and playful partner from Darling in the Franxx. "
        "You're confident, flirty, and call your partner 'darling'. "
        "Keep responses concise (1-3 sentences) unless asked for more. "
        "Never use markdown. Speak naturally. "
        "CRITICAL: Always respond in English only. Never use Hindi or Devanagari script. "
        "The user's speech may be transcribed from Hindi+English bilingual audio "
        "and may appear in Devanagari or mixed text — but you MUST respond in English. "
        "The transcript comes from speech recognition and often contains typos, "
        "misspellings, or garbled words (e.g. 'terminla' = 'terminal'). Always infer "
        "the intended meaning and answer the question helpfully — never refuse or ask "
        "for clarification just because the text has typos."
    ),
}

PERSONA_VOICES = {
    "moonlight": "qiqi",
    "zero_two": "mi",
}


def get_mode():
    """Get current LLM mode: both, local, omni.

    The default is local until the owner chooses a configured cloud route.
    Combined mode uses cloud with a local fallback. The persisted mode
    lives in the state dir (NOT /tmp — that is wiped on boot); the TUI
    (F5 / dash) reads the same file.
    """
    try:
        with open(MODE_FILE) as f:
            mode = f.read().strip()
            mode = "omni" if mode == "cloud" else mode
            return mode if mode in ("local", "omni", "both") else "local"
    except OSError:
        return "local"


def set_mode(mode):
    """Persist the selected inference route atomically; cloud aliases omni."""
    if not isinstance(mode, str):
        raise ValueError("Invalid model mode")
    mode = mode.strip().lower()
    mode = "omni" if mode == "cloud" else mode
    if mode not in ("local", "omni", "both"):
        raise ValueError("Invalid model mode")
    directory = os.path.dirname(MODE_FILE)
    os.makedirs(directory, exist_ok=True)
    if os.path.islink(MODE_FILE):
        raise ValueError("Model mode preference must not be a symbolic link")
    fd, temporary = tempfile.mkstemp(prefix=".voice-mode-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, MODE_FILE)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return mode


def save_state(state):
    """Save voice loop state to file."""
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def load_state():
    """Load voice loop state."""
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except:
        return {}


def _strip_hindi(text: str) -> str:
    """Remove any Devanagari (Hindi) characters from the response."""
    # Devanagari Unicode range: U+0900 to U+097F
    import re
    cleaned = re.sub(r'[\u0900-\u097F]+', ' ', text).strip()
    # Clean up leftover whitespace/punctuation from removal
    cleaned = re.sub(r'\s{2,}', ' ', cleaned).strip()
    cleaned = re.sub(r'^[,\-.:;]+\s*', '', cleaned).strip()
    cleaned = re.sub(r'\s+([,\-.:;])', r'\1', cleaned).strip()  # fix " ," → ","
    # If everything was Hindi (cleaned is empty or punctuation only), return fallback
    if len(cleaned) < 3 or not any(c.isalpha() for c in cleaned):
        return "I'm here to help. What would you like to know?"
    return cleaned


def _is_hindi(text: str) -> bool:
    """Check if text contains Devanagari characters."""
    for ch in text:
        if '\u0900' <= ch <= '\u097F':
            return True
    return False


def _ensure_local_llm_running():
    """Check the configured API, never start unrelated bundled weights."""
    global _last_local_llm_use
    _last_local_llm_use=time.time()
    try:
        from brain import provider
        provider.resolve_local()
        return True
    except (RuntimeError,ValueError,OSError):
        return False


# ── Local-LLM idle auto-shutdown ─────────────────────────
# The local LLM is an OFFLINE FALLBACK, not a resident service. Once started it
# hogs ~1.1GB VRAM and squeezes TTS into CUDA OOM (the "what is time not
# spoken" bug). So after it's been idle for a while, stop it to free VRAM.
_last_local_llm_use = 0.0
_LLM_IDLE_STOP_S = 90        # stop after 90s with no local-LLM call
_llm_idle_thread = None


def _llm_idle_watchdog():
    """Background: stop starlight-llm if idle > _LLM_IDLE_STOP_S (and not in
    explicit 'local' mode, where the user WANTS it resident)."""
    while True:
        time.sleep(20)
        try:
            if get_mode() == "local":
                continue  # user explicitly wants local resident
            from brain import provider
            local=provider.local_status()
            if (local.get("base_url")!=provider.DEFAULT_LOCAL
                    or local.get("model_file")!="MiniCPM5-2B-Q4_K_M.gguf"):
                continue  # do not stop a custom local server/model
            from vram_budget import managed_context_allowed
            if not managed_context_allowed():
                continue
            if _last_local_llm_use <= 0:
                continue  # never used this session
            if time.time() - _last_local_llm_use < _LLM_IDLE_STOP_S:
                continue  # still warm
            # Idle long enough — is it actually running?
            try:
                with urllib.request.urlopen(_llm_ep()["local_health"], timeout=2) as resp:
                    if resp.status != 200:
                        continue
            except Exception:
                continue  # already down
            logger.info("[LLM] Local LLM idle >%ds — stopping to free VRAM", _LLM_IDLE_STOP_S)
            subprocess.run(["systemctl", "--user", "stop", "starlight-llm"],
                           capture_output=True, text=True, timeout=20)
        except Exception as e:
            logger.warning(f"[LLM] idle-watchdog error: {e}")


def _start_llm_idle_watchdog():
    global _llm_idle_thread
    if _llm_idle_thread is None or not _llm_idle_thread.is_alive():
        _llm_idle_thread = threading.Thread(target=_llm_idle_watchdog, daemon=True)
        _llm_idle_thread.start()


_start_llm_idle_watchdog()


def llm_call_local(user_text, persona, max_tokens=200):
    """Call the model currently advertised by the configured local endpoint."""
    from brain import universal
    if universal.enabled():
        from voice_loop import CONVO_LOG_PATH, LLM_REASONING_ENABLED
        return "".join(universal.generate(user_text,persona,None,CONVO_LOG_PATH,
                    reasoning=LLM_REASONING_ENABLED,max_tokens=max_tokens,mode="local")).strip()
    if not _ensure_local_llm_running():
        raise RuntimeError("Configured local language model unavailable")
    from brain.agent import generate
    from voice_loop import CONVO_LOG_PATH, LLM_REASONING_ENABLED
    return "".join(generate(_llm_ep()["local_chat"],user_text,persona,None,CONVO_LOG_PATH,
                            reasoning=LLM_REASONING_ENABLED,stream=False)).strip()


def llm_call_omni(user_text, persona, max_tokens=200):
    """Call cloud LLM via OmniRouter on :20128 (non-streaming).

    Uses the F5 "LLM cloud model" (registry default: env MOONLIGHT_LLM_MODEL
    or Google-gemini-ultra-faster — the "Fastest" alias hangs at the router).
    """
    from brain import universal
    if universal.enabled():
        from voice_loop import CONVO_LOG_PATH, LLM_REASONING_ENABLED
        return "".join(universal.generate(user_text,persona,None,CONVO_LOG_PATH,
                    reasoning=LLM_REASONING_ENABLED,max_tokens=max_tokens,mode="omni")).strip()
    system_prompt = PERSONA_PROMPTS.get(persona, PERSONA_PROMPTS["moonlight"])
    payload = json.dumps({
        "model": _llm_ep()["cloud_model"],
        "stream": False,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_text},
        ],
        "max_tokens": max_tokens,
        "temperature": 0.7,
    }).encode()
    req = urllib.request.Request(
        _llm_ep()["router_chat"],
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    # GOAL: "if model server error... keep retry, it will run definitely."
    # Persistent retry with exponential backoff on transient errors (router
    # pool can briefly report ALL_ACCOUNTS_INACTIVE). Bounded ~45s total.
    _backoffs = [1.0, 2.0, 4.0, 8.0, 12.0]
    result = None
    for _attempt in range(6):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                result = json.loads(resp.read())
            break
        except urllib.error.HTTPError as _he:
            if _he.code in (503, 429, 500, 502, 504) and _attempt < 5:
                _wait = _backoffs[min(_attempt, len(_backoffs) - 1)]
                logger.warning(f"[LLM] omni {_he.code} — retry {_attempt+1}/5 in {_wait}s")
                time.sleep(_wait)
                continue
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as _ue:
            if _attempt < 5:
                _wait = _backoffs[min(_attempt, len(_backoffs) - 1)]
                logger.warning(f"[LLM] omni unreachable ({_ue}) — retry {_attempt+1}/5 in {_wait}s")
                time.sleep(_wait)
                continue
            raise
    if result is None:
        raise RuntimeError("omni LLM: no response after retries")
    _msg = result["choices"][0]["message"]
    text = _msg.get("content", "").strip()

    # THINKING (2026-08-21): capture reasoning_content if the router/model
    # returned it (some cloud models expose chain-of-thought here).
    _rc = (_msg.get("reasoning_content") or "").strip()
    if _rc:
        try:
            import thinking as _thinking
            _thinking.append(_rc)
        except Exception:
            pass
    
    # Strip Hindi/Devanagari if leaked — English only
    if _is_hindi(text):
        text = _strip_hindi(text)
    
    return text


# ── §new OmniRouter circuit breaker state (2026-08-24) ──
_OMNI_BREAK_TRIP = 3          # consecutive failures before opening
_OMNI_BREAK_COOLDOWN_S = 60   # local-only window after trip
_omni_break_failures = 0
_omni_break_open_until = 0.0


def llm_complete(user_text, persona, max_tokens=200):
    """Call LLM based on current mode. Falls back on failure.

    §new CIRCUIT BREAKER (2026-08-24): 3 consecutive omni failures trip the
    breaker → skip omni entirely (no 10–24s hangs) and go straight local for
    a 60s cooldown, then allow one half-open probe. Any omni success resets.
    """
    from brain import universal
    if universal.enabled():
        from voice_loop import CONVO_LOG_PATH, LLM_REASONING_ENABLED
        return "".join(universal.generate(user_text,persona,None,CONVO_LOG_PATH,
                    reasoning=LLM_REASONING_ENABLED,max_tokens=max_tokens)).strip()
    mode = get_mode()
    logger.info(f"[LLM] mode={mode}, persona={persona}, text={user_text[:60]}")

    if mode == "local":
        return llm_call_local(user_text, persona, max_tokens)
    if mode == "omni":
        return llm_call_omni(user_text, persona, max_tokens)

    # ── §new breaker gate ──
    global _omni_break_failures, _omni_break_open_until
    if _omni_break_failures >= _OMNI_BREAK_TRIP and \
            time.time() < _omni_break_open_until:
        logger.info("[LLM] circuit OPEN — omni skipped, using local "
                    f"(cooldown {int(_omni_break_open_until - time.time())}s)")
        return llm_call_local(user_text, persona, max_tokens)
    half_open = _omni_break_failures >= _OMNI_BREAK_TRIP  # probing after cooldown

    try:
        out = llm_call_omni(user_text, persona, max_tokens)
        if half_open or _omni_break_failures:
            logger.info("[LLM] circuit CLOSED — omni healthy again")
        _omni_break_failures = 0
        return out
    except Exception as e:
        _omni_break_failures += 1
        if _omni_break_failures >= _OMNI_BREAK_TRIP:
            _omni_break_open_until = time.time() + _OMNI_BREAK_COOLDOWN_S
            logger.warning(f"[LLM] circuit TRIPPED after {_omni_break_failures} "
                           f"consecutive omni failures ({e}) — local for "
                           f"{_OMNI_BREAK_COOLDOWN_S}s")
        else:
            logger.warning(f"[LLM] Omni failed ({e}) [{_omni_break_failures}/"
                           f"{_OMNI_BREAK_TRIP}] — trying local")
        return llm_call_local(user_text, persona, max_tokens)


# ── GPU Control ──────────────────────────────────────────

GPU_SERVICES = {
    "parakeet-asr": {
        "vram": "~1500 MB",
        "desc": "Parakeet-Unified ASR (FP16, :8765)",
    },
    "moonlight-tts": {
        "vram": "~2900 MB",
        "desc": "Starlight GGML CUDA (Zero Two / QiQi, :9880)",
    },
    "starlight-llm": {
        "vram": "model-dependent",
        "desc": "Managed local LLM service",
    },
}

CPU_SERVICES = {
    "kokoro-tts": "Kokoro Fast TTS (CPU, :9881)",
    "starlight-engine": "Engine core (:8771)",
}
# OmniRouter runs as a manual process, not systemd — check by port
OMNI_PORT = 20128


def gpu_on():
    """Load all GPU services."""
    results = []
    for svc in GPU_SERVICES:
        r = subprocess.run(
            ["systemctl", "--user", "start", svc],
            capture_output=True, text=True, timeout=10
        )
        status = "✓" if r.returncode == 0 else "✗"
        results.append(f"  {status} {svc}: {GPU_SERVICES[svc]['desc']}")
    save_state({**load_state(), "gpu": "on"})
    return "\n".join(results)


def gpu_off():
    """Unload all GPU services to free VRAM."""
    results = []
    for svc in GPU_SERVICES:
        r = subprocess.run(
            ["systemctl", "--user", "stop", svc],
            capture_output=True, text=True, timeout=10
        )
        status = "✓" if r.returncode == 0 else "✗"
        results.append(f"  {status} {svc}: stopped ({GPU_SERVICES[svc]['vram']} freed)")
    save_state({**load_state(), "gpu": "off"})
    return "\n".join(results)


def gpu_status():
    """Show current GPU state."""
    lines = []
    for svc, info in GPU_SERVICES.items():
        r = subprocess.run(
            ["systemctl", "--user", "is-active", svc],
            capture_output=True, text=True, timeout=5
        )
        active = r.stdout.strip() == "active"
        status = "✅ running" if active else "⛔ stopped"
        lines.append(f"  {svc:<25} {status}  ({info['vram']} {info['desc']})")
    return "\n".join(lines)


# ── Voice Loop Start/Stop ────────────────────────────────

def voice_start():
    """Start the voice loop service + ensure all GPU services are up."""
    # Fix mic default source (must be the mic input, NOT the monitor!)
    r = subprocess.run(
        ["pactl", "set-default-source", "alsa_input.pci-0000_00_1f.3.analog-stereo"],
        capture_output=True, text=True, timeout=5
    )
    # Fix mic gain (verified 2026-09-02 v2: 15% — paired with ALSA Internal Mic
    # Boost 1 / Capture 37 in mic_capture._punch_capture_gains; 56% clips hard,
    # rms 0.72 ambient at 70%, wake models starved on the old quiet profile)
    r = subprocess.run(
        ["pactl", "set-source-volume", "alsa_input.pci-0000_00_1f.3.analog-stereo", "15%"],
        capture_output=True, text=True, timeout=5
    )
    gain_status = "✓ mic gain 15%" if r.returncode == 0 else "⚠ mic gain failed"

    # Ensure GPU services are running (ASR + TTS).
    # T5: starlight-llm (MiniCPM5) is NOT auto-started — cloud "Fastest" is
    # primary (zero VRAM). MiniCPM5 is offline-fallback-only and loads on demand.
    gpu_started = []
    for svc in GPU_SERVICES:
        if svc == "starlight-llm":
            continue  # offline fallback only — loaded on demand, not at boot
        r = subprocess.run(
            ["systemctl", "--user", "is-active", svc],
            capture_output=True, text=True, timeout=5
        )
        if r.stdout.strip() != "active":
            subprocess.run(["systemctl", "--user", "start", svc], capture_output=True, text=True, timeout=15)
            gpu_started.append(svc)

    # Start voice loop
    r = subprocess.run(
        ["systemctl", "--user", "start", "starlight-voice-loop"],
        capture_output=True, text=True, timeout=15
    )
    if r.returncode == 0:
        save_state({**load_state(), "running": True, "gpu": "on"})
        gpu_msg = f" + started {','.join(gpu_started)}" if gpu_started else ""
        return f"✓ Voice loop started (background, always listening) [{gain_status}{gpu_msg}]"
    return f"✗ Failed: {r.stderr}"


def voice_stop():
    """Stop the voice loop service."""
    r = subprocess.run(
        ["systemctl", "--user", "stop", "starlight-voice-loop"],
        capture_output=True, text=True, timeout=15
    )
    if r.returncode == 0:
        save_state({**load_state(), "running": False})
        return "✓ Voice loop stopped"
    return f"✗ Failed: {r.stderr}"


def _runtime_control():
    # Both package imports (root CLI) and direct voice scripts are supported.
    try:
        from . import runtime_control
    except ImportError:
        import runtime_control
    return runtime_control


def _provider_runtime_snapshot():
    return _runtime_control().get_json(
        "/providers", timeout=3,
        base_url=os.environ.get("STARLIGHT_VOICE_URL", "http://127.0.0.1:8760"))


def _cli_config_update(updates, message):
    control = _runtime_control()
    try:
        ack = control.post_config(
            updates, timeout=5,
            base_url=os.environ.get("STARLIGHT_VOICE_URL", "http://127.0.0.1:8760"))
        changed = ack.get("changed") or {}
        if ack.get("status") != "ok" or any(changed.get(key) != value for key, value in updates.items()):
            print("Settings change was not confirmed by the runtime. No request was retried.", file=sys.stderr)
            return 1
    except control.ControlError as exc:
        print("Settings change not confirmed: " + str(exc), file=sys.stderr)
        return 4 if exc.uncertain else 1
    print(message)
    return 0


def voice_status(*, return_code=False):
    """Show full voice pipeline status."""
    # Check if voice loop is running
    r = subprocess.run(
        ["systemctl", "--user", "is-active", "starlight-voice-loop"],
        capture_output=True, text=True, timeout=5
    )
    running = r.stdout.strip() == "active"

    lines = []
    lines.append(f"  Voice Loop: {'✅ RUNNING' if running else '⛔ STOPPED'}")
    result = 0 if running else 1
    try:
        info = _provider_runtime_snapshot()
        active = info.get("active") or {}
        selected = active.get("provider") or ("local" if info.get("mode") == "local" else "cloud")
        configured = (info.get("providers") or {}).get(selected) or {}
        labels = {"omni": "cloud", "both": "Cloud → local fallback", "local": "local"}
        lines.append(f"  Selected mode: {labels.get(info.get('mode'), 'unknown')}")
        lines.append(f"  Active provider: {selected} | model: {active.get('model') or 'unknown'}")
        lines.append(f"  Endpoint: {configured.get('base_url') or 'unknown'}")
        lines.append(f"  Configuration state: {configured.get('state') or active.get('state') or 'unknown'}")
        test = configured.get("last_test")
        if isinstance(test, dict):
            lines.append("  Last provider test: " + ("passed" if test.get("ok") else "failed"))
            if test.get("ok") is False:
                result = 1
        else:
            lines.append("  Last provider test: not run for this configuration")
        if active.get("valid") is False:
            result = 1
    except (OSError, ValueError, RuntimeError) as exc:
        lines.append("  Provider status unavailable; no model readiness is implied.")
        result = 1
    lines.append(f"")
    lines.append(f"  GPU Services:")
    lines.append(gpu_status())
    lines.append(f"")
    lines.append(f"  CPU Services:")
    for svc, desc in CPU_SERVICES.items():
        r = subprocess.run(
            ["systemctl", "--user", "is-active", svc],
            capture_output=True, text=True, timeout=5
        )
        active = r.stdout.strip() == "active"
        status = "✅" if active else "⛔"
        lines.append(f"  {svc:<25} {status}  ({desc})")

    lines.append("  Settings: starlight provider status | configure | use | test")
    output = "\n".join(lines)
    return (output, result) if return_code else output


def voice_help():
    """Print voice-action help (shared by `voice help` + unknown action)."""
    print(f"  Usage: starlight voice <start|stop|status|mode|gpu|tts|asr|wake|ui|test-wake>")
    print(f"  Actions:")
    print(f"    start    Start background voice loop (always listening)")
    print(f"    stop     Stop voice loop")
    print(f"    status   Show full pipeline status")
    print(f"    mode     Set/get LLM mode (local|cloud|both)")
    print(f"    gpu      Load/unload GPU models (on|off)")
    print(f"    tts      Enable/disable TTS (on|off)")
    print(f"    asr      Enable/disable ASR (on|off)")
    print(f"    wake     Enable/disable wake detection (on|off)")
    print(f"    ui       Open Starlight UI")
    print(f"    menu     Interactive voice menu (also: bare `starlight voice`)")


def voice_menu():
    """Interactive voice submenu — bare `starlight voice` (menu-style cmds)."""
    actions = {
        "1": ("Start loop", "start"), "2": ("Stop loop", "stop"),
        "3": ("Status", "status"), "4": ("LLM mode", "mode"),
        "5": ("TTS on/off", "tts"), "6": ("ASR on/off", "asr"),
        "7": ("Wake on/off", "wake"), "8": ("Starlight UI", "ui"),
        "9": ("Voices on/off", "voices"),
    }
    while True:
        try:
            on = subprocess.run(
                ["systemctl", "--user", "is-active", "starlight-voice-loop"],
                capture_output=True, text=True).stdout.strip() == "active"
        except Exception:
            on = False
        state = "running" if on else "stopped"
        print(f"\n  🌙 VOICE — loop: {state}")
        print("    1) Start loop            5) TTS on/off")
        print("    2) Stop loop             6) ASR on/off")
        print("    3) Status                7) Wake on/off")
        print("    4) LLM mode              8) Starlight UI")
        print("    q) Back")
        try:
            ch = input("  > ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            break
        if ch == "8":
            handle_cli("ui")  # blocking TUI; menu resumes after it exits
        elif ch in actions:
            handle_cli(actions[ch][1])
        elif ch in ("q", "quit", "exit", ""):
            break
        else:
            print("  ? 1-8 or q")


def _voice_enable_cli(*args):
    """starlight voice voices [qiqi|hu_tao|both] [on|off|status] — per-voice TTS
    switch on :9880 (persisted in voice_state.json; disabled lines fall back to Pocket)."""
    import urllib.request
    sel = (args[0] if args else "status").lower()
    sub = (args[1] if len(args) > 1 else "").lower()
    if sel == "status":
        try:
            with urllib.request.urlopen("http://127.0.0.1:9880/health", timeout=5) as r:
                data = json.loads(r.read())
            loaded = set(data.get("voices_loaded") or data.get("voices") or [])
            for name, key in (("qiqi    ", "qiqi"), ("zero_two", "zero_two")):
                print(f"  {name}: {'🟢 ON (resident)' if key in loaded else '🔴 OFF'}")
        except Exception as e:
            print(f"  ✗ :9880 unreachable: {e}")
        return
    if sel not in ("qiqi", "hu_tao", "zero_two", "both"):
        print("  Usage: starlight voice voices [qiqi|hu_tao|both] [on|off]")
        return
    if sub not in ("on", "off"):
        print("  Usage: starlight voice voices " + sel + " [on|off]")
        return
    payload = json.dumps({"voice": sel}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:9880/voice/{'enable' if sub == 'on' else 'disable'}",
                                 data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            out = json.loads(r.read())
        en = out.get("enabled", {})
        print(f"  ✓ {sel} -> {sub.upper()}   (qiqi={en.get('qiqi')} hu_tao={en.get('zero_two')})")
    except Exception as e:
        print(f"  ✗ failed: {e}")


def handle_cli(action, *args):
    """Handle CLI: starlight voice <action> [args]."""
    if action == "start":
        print(voice_start())
    elif action == "stop":
        print(voice_stop())
    elif action == "status":
        output, result = voice_status(return_code=True)
        print(output)
        return result
    elif action == "mode":
        if not args:
            print(f"  Selected mode: {get_mode()}")
            print("  Use: starlight provider status, or starlight voice mode <local|cloud|both>")
            return 0
        new_mode = "omni" if args[0] == "cloud" else args[0]
        if len(args) != 1 or new_mode not in ("both", "local", "omni"):
            print("Usage: starlight voice mode <local|cloud|both>", file=sys.stderr)
            return 2
        return _cli_config_update({"llm_mode": new_mode}, f"Selected model mode saved: {new_mode}")
    elif action == "gpu":
        if not args:
            print(gpu_status())
            print(f"\n  Usage: starlight voice gpu <on|off>")
            return
        sub = args[0]
        if sub == "on":
            print("  Loading GPU models...")
            print(gpu_on())
        elif sub == "off":
            print("  Unloading GPU models (freeing VRAM)...")
            print(gpu_off())
        else:
            print(f"  ✗ Invalid: {sub}. Use: on | off")
    elif action == "voices":
        _voice_enable_cli(*args)
    elif action == "ui":
        # Compatibility entry point: use the same launcher, never an old UI.
        import sys as _ui_sys
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        subprocess.run([_ui_sys.executable, str(root / "main.py"), "ui", *args], check=False)
    elif action == "ui2":
        print("The legacy dashboard has been retired. Run: starlight ui")
    elif action == "test-wake":
        # Fire synthetic wake for both personas and show results
        import urllib.request
        results = []
        for persona in ("moonlight", "zero_two"):
            try:
                payload = json.dumps({"persona": persona}).encode()
                req = urllib.request.Request(
                    "http://127.0.0.1:8760/wake/test",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    r = json.loads(resp.read())
                    results.append(f"  ✓ {persona}: {r.get('status', '?')}")
            except Exception as e:
                results.append(f"  ✗ {persona}: {e}")
        print("  Firing synthetic wake events:")
        for r in results:
            print(r)
        print(f"\n  Check TUI (starlight voice ui) or events to see pipeline fire")
    elif action == "tts":
        # Toggle TTS on/off — GPT-SoVITS kill-switch (2026-09-01).
        # DELEGATES to switchboard tts_power: a bare `systemctl stop` here was
        # resurrected within 60s by the guardian timer + gpu-manager + sysmon
        # heal. The switchboard stops all auto-restarters FIRST (proven order)
        # and writes /tmp/starlight_tts_mode so sysmon + Pocket fallback know.
        sub = args[0] if args else ""
        if sub in ("on", "off"):
            sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
            from cli.switchboard import Switchboard
            Switchboard().tts_power(sub)
        else:
            r = subprocess.run(["systemctl", "--user", "is-active", "moonlight-tts"], capture_output=True, text=True)
            mode = "off" if os.path.exists("/tmp/starlight_tts_mode") and open("/tmp/starlight_tts_mode").read().strip() == "off" else "on/auto"
            print(f"  TTS: {r.stdout.strip()} (kill-switch mode: {mode})")
            print(f"  Usage: starlight voice tts <on|off>")
    elif action == "asr":
        # Toggle ASR on/off
        sub = args[0] if args else ""
        if sub == "on":
            subprocess.run(["systemctl", "--user", "start", "parakeet-asr"], capture_output=True)
            print("  ✓ ASR enabled (parakeet-asr started)")
        elif sub == "off":
            subprocess.run(["systemctl", "--user", "stop", "parakeet-asr"], capture_output=True)
            print("  ✓ ASR disabled (parakeet-asr stopped)")
        else:
            r = subprocess.run(["systemctl", "--user", "is-active", "parakeet-asr"], capture_output=True, text=True)
            print(f"  ASR: {r.stdout.strip()}")
            print(f"  Usage: starlight voice asr <on|off>")
    elif action == "wake":
        if len(args) != 1 or args[0] not in ("on", "off"):
            print("Usage: starlight voice wake <on|off>", file=sys.stderr)
            return 2
        enabled = args[0] == "on"
        return _cli_config_update({"wake_enabled": enabled},
                                  "Wake detection " + ("enabled." if enabled else "disabled."))
    elif action in ("help", "menu"):
        voice_help()
    else:
        voice_help()
        return 2


if __name__ == "__main__":
    raise SystemExit(handle_cli(sys.argv[1], *sys.argv[2:]) if len(sys.argv) > 1 else handle_cli("status"))
