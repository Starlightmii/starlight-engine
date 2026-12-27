"""Owner controls run out of the UI thread and never echo an unlock phrase."""
from __future__ import annotations

from .. import runtime_control
from .engine import ENGINE


def parse(text):
    parts = text.split(maxsplit=1)
    command = parts[0].lower() if parts else ""
    rest = parts[1].strip() if len(parts) > 1 else ""
    if command == "/unlock":
        if rest:
            raise ValueError("Use /unlock without a phrase.")
        return "/power/unlock", {}
    if command == "/lock":
        if not rest or len(rest) > 240:
            raise ValueError("Use /lock followed by your spoken unlock phrase.")
        return "/power/lock", {"phrase": rest}
    if command != "/power":
        return None
    mode = rest.lower().replace("-", "_")
    if mode in ("", "status"):
        return "/power/status", None
    if mode in ("power_save", "save", "power save", "balanced", "stt_off", "boost"):
        return "/power/mode", {"mode": "power_save" if mode in ("power save", "save") else mode}
    fields = mode.split()
    if len(fields) == 2 and fields[0] in ("stt", "tts", "llm") and fields[1] in ("on", "off"):
        return "/power/mode", {"component": fields[0], "enabled": fields[1] == "on"}
    raise ValueError("Use /power save, balanced, boost, or stt/tts/llm on/off.")


def service_busy(app):
    """One local service change at a time across Workers, Doctor and Power."""
    return bool(getattr(app, "_unit_pending", False) or getattr(app, "_power_pending", False))


def launch(app, text):
    try:
        request = parse(text)
    except ValueError as exc:
        app.flash(str(exc))
        return True
    if not request:
        return False
    # A model reload may run for a minute. Keep the silence switch and
    # status probe available while the services are starting.
    group = {"/power/status": "probe", "/power/mode": "power"}.get(request[0], "lock")
    pending = f"_{group}_pending"
    if getattr(app, pending, False) or (group == "power" and service_busy(app)):
        app.flash("Control already in progress · use /power to check")
        return True
    if request[1] is not None and getattr(app, "_muted", False):
        request = (request[0], dict(request[1], audible=False))
    setattr(app, pending, True)
    app.flash("Checking power…" if request[1] is None else "Applying local control…")

    def run():
        try:
            message = send(*request)
        except Exception:
            message = "Unconfirmed · use /power before trying again"
        app.call_from_thread(complete, message)

    def complete(message):
        setattr(app, pending, False)
        # Never copy an echoed unlock phrase to the header or the drawer.
        phrase = (request[1] or {}).get("phrase")
        if phrase and phrase.casefold() in message.casefold():
            message = "Check wake lock status in F11."
        app.flash(message)
        app.notice("info", "Power & wake lock", message)
        if group == "power" and hasattr(app, "refresh_services"):
            app.refresh_services()
        panel = getattr(app.screen, "power_finished", None)
        if panel and group != "probe":
            panel(message)

    app.run_worker(run, thread=True, group=f"power-{group}", exit_on_error=False)
    return True


def send(path, body):
    try:
        if body is None:
            data = ENGINE.power_status()
            wake = data.get("wake_lock", {})
            mib = data.get("gpu", {}).get("starlight_mib")
            state = "locked" if wake.get("locked") else wake.get("listener", "unknown")
            memory = f"{mib} MiB" if mib is not None else "GPU unknown"
            errors = data.get("errors") or []
            return " · ".join(str(s) for s in (data.get("mode", "unknown"), state,
                               memory, data.get("persona"), errors[0] if errors else wake.get("notice")) if s)
        result = ENGINE.change_power(path, body)
        return str(result.get("message", "Check /power for details."))
    except runtime_control.ControlError as exc:
        data = exc.response or {}
        return (data.get("message") or data.get("error") or
                "Unconfirmed · check /power before trying again")


def live_power():
    """Only use fresh coordinator telemetry to explain a missing engine."""
    from .store import STORE
    if not STORE.get("core_up") or STORE.sample_age("stats") > 6:
        return {}
    return (STORE.get("stats") or {}).get("power") or {}


def voice_state(stats):
    """Shared voice status for the header, dashboard, chat and caption view."""
    power = stats.get("power") or {}
    lock = power.get("wake_lock") or {}
    paused = bool(stats.get("mic_muted") or (stats.get("capture") or {}).get("running") is False)
    if lock.get("locked"):
        if paused:
            hint = "Mic paused · /unlock"
        elif lock.get("listener") == "unavailable":
            hint = "Voice unlock unavailable · /unlock"
        else:
            hint = "Say your unlock phrase or type /unlock"
        return "Locked", hint
    if power.get("transitioning") or lock.get("recovering"):
        return "Switching", "Checking local engines"
    if (power.get("components") or {}).get("stt") is False:
        if paused:
            return "Mic paused", "Speech recognition off · /power boost"
        if lock.get("listener") == "cpu_kws":
            return "CPU wake", "Say “Starlight wake up” or type /power boost"
        return "STT off", "Voice wake unavailable · /power boost"
    return None


def input_block(stats, *, bench=False):
    """Explain why a live mic or caption prompt would be misleading.

    The independent F8 bench borrows the mic by muting the assistant. Only
    that exact temporary hold may coexist with an active bench.
    """
    state = voice_state(stats)
    if state:
        return state
    if stats.get("mic_user_muted") or (stats.get("mic_muted") and
            not (bench and stats.get("mic_muted_owner") == "tui4:stt")):
        owner = stats.get("mic_muted_owner")
        if not stats.get("mic_user_muted") and owner not in (None, "", "user", "tui4"):
            return "Mic in use", "Another session is using the mic"
        return "Mic paused", "F1 · M to resume voice input"
    if stats.get("voice_loop_enabled") is False:
        return "Voice disabled", "Check voice settings in F5"
    if (stats.get("capture") or {}).get("running") is False:
        return "Mic stopped", "F6 · Check microphone capture"
    return None


def persona_command(text):
    """Parse session-only overlays. Existing persistent voice settings stay separate."""
    command, _, key = text.strip().lower().partition(" ")
    if command != "/persona":
        return None
    return {"jarvis": "switch to jarvis mode", "cat": "act like a cat",
            "cat off": "turn off cat mode", "mi": "switch to mi mode",
            "default": "restore default persona"}.get(key.strip())
