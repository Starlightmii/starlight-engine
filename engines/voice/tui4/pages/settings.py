"""F5 Settings — the live config registry, ported from v1 (voice_tui.py).

`actions()` is the single source of truth: the same (section, label, value,
kind, key) rows drive BOTH this screen and the Ctrl+P palette. Every value is
real (engine /config, systemd states, /tmp mode file); every action maps 1:1
to v1's do_palette_action handlers.
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.request

from textual import work
from textual.widgets import Static

from ..engine import ENGINE
from ..theme import STATUS_GLYPH
from .. import cadence


def _cadence_ms() -> int:
    return cadence.MS

REFRESH_MS = [250, 500, 1000, 2000]
PRESETS = {"high": ("normal", 0.30, 0.15),
           "normal": ("strict", 0.40, 0.20),
           "strict": ("high", 0.22, 0.10)}


def _get(path: str):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8760{path}", timeout=3) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _post(path: str, payload: dict) -> bool:
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:8760{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5)
        return True
    except Exception:
        return False


def _svc(unit: str) -> bool:
    return subprocess.run(
        ["systemctl", "--user", "is-active", unit],
        capture_output=True, text=True).stdout.strip() == "active"


def _mode() -> str:
    try:
        return open("/tmp/starlight_voice_mode").read().strip() or "both"
    except OSError:
        return "both"


def _dev(gpu_unit: str, cpu_unit: str) -> str:
    """Device switch value: which of the mutually-exclusive units is up."""
    if _svc(gpu_unit):
        return "gpu"
    if _svc(cpu_unit):
        return "cpu"
    return "off"


_CACHE: tuple[float, list] | None = None
CACHE_TTL = 2.0  # s — palette per-keystroke reads cached registry


def actions(force: bool = False) -> list[tuple[str, str, str, str, str]]:
    """(section, label, current value, kind, action key) — values are REAL."""
    global _CACHE
    import time as _t
    if not force and _CACHE and _t.time() - _CACHE[0] < CACHE_TTL:
        return _CACHE[1]
    cfg = _get("/config") or {}
    wake = (cfg.get("wake") or {})
    thr = (wake.get("threshold") or {})
    wm = float(thr.get("moonlight", 0.3))
    wz = float(thr.get("zero_two", 0.3))
    vad = (cfg.get("vad") or {})
    bi = (cfg.get("barge_in") or {})
    try:
        stats = ENGINE.stats() or {}
    except Exception:
        stats = {}
    mic_lbl = (stats.get("capture") or {}).get("device_label", "analog")
    rows = [
        ("VOICE", "Wake words", "on" if wm <= 0.5 else "off", "toggle", "wake"),
        ("VOICE", "Wake sensitivity",
         "high" if wm <= 0.22 else ("normal" if wm <= 0.3 else "off"),
         "cycle", "wake_sens"),
        ("VOICE", "Wake thr · moonlight", f"{wm:.2f}", "cycle", "wake_moon"),
        ("VOICE", "Wake thr · zero_two", f"{wz:.2f}", "cycle", "wake_zt"),
        ("VOICE", "Semantic VAD",
         "on" if vad.get("semantic_enabled", True) else "off", "toggle",
         "semantic"),
        ("VOICE", "VAD silence",
         f"{float(vad.get('silence_threshold', 0.9)):.1f}s", "cycle",
         "vad_sil"),
        ("VOICE", "Barge-in RMS", f"{float(bi.get('rms_threshold', 0.06)):.2f}",
         "cycle", "bi_rms"),
        ("VOICE", "Backchannels",
         "on" if (cfg.get("backchannel") or {}).get("enabled", True) else "off",
         "toggle", "backchannel"),
        ("VOICE", "AEC",
         "on" if (cfg.get("aec") or {}).get("enabled", True) else "off",
         "toggle", "aec"),
        ("PIPELINE", "LLM mode", _mode(), "cycle", "llm_mode"),
        ("PIPELINE", "ASR device",
         _dev("parakeet-asr", "parakeet-cpu"), "cycle", "asr_device"),
        ("PIPELINE", "LLM device",
         _dev("starlight-llm", "starlight-llm-cpu"), "cycle",
         "llm_device"),
        ("PIPELINE", "TTS voices (GPU)",
         "on" if _svc("moonlight-tts") else "off", "toggle", "tts_voices"),
        ("PIPELINE", "Pocket workers (CPU)",
         "on" if _svc("pocket-tts") else "off", "toggle", "pocket"),
        ("PIPELINE", "Mic input", mic_lbl, "cycle", "mic"),
        ("TEST", "Fire wake · moonlight", "→", "action", "test_moon"),
        ("TEST", "Fire wake · zero_two", "→", "action", "test_zt"),
        ("TEST", "Speak test (qiqi)", "→", "action", "speak_test"),
        ("TEST", "Replay last wake (replay)", "→", "action", "wake_replay"),
        ("UI", "Refresh interval", f"{_cadence_ms()}ms", "cycle", "refresh"),
    ]
    _CACHE = (_t.time(), rows)
    return rows


def run(key: str, app=None) -> str:
    """Execute a registry action → ack line (v1 do_palette_action parity).

    `app` optional: only the refresh action needs it (cadence reschedule).
    """
    items = {k: (val, kind)
             for _sec, _lbl, val, kind, k in actions(force=True)}
    item = items.get(key)
    if not item:
        return f"✗ unknown action {key}"
    val, kind = item

    def cyc(cur, lo, hi, step):
        v = float(cur) + step
        return round(lo, 2) if v > hi else round(v, 2)

    if key == "wake":
        on = not (val == "on")
        return f"wake {'on' if on else 'off'} ✓" if _post(
            "/config", {"wake_enabled": on}) else "✗ engine offline"
    if key in ("wake_moon", "wake_zt"):
        who = "moonlight" if key == "wake_moon" else "zero_two"
        v = cyc(val, 0.10, 0.90, 0.05) if kind == "cycle" else float(val)
        return f"{who} thr {v:.2f} ✓" if _post(
            "/config", {"wake": {"threshold": {who: v}}}) else "✗ engine offline"
    if key == "wake_sens":
        nxt, m, z = PRESETS.get(val, ("high", 0.22, 0.10))
        return (f"wake sensitivity → {nxt} (m {m}/zt {z}) ✓" if _post(
            "/config", {"wake": {"threshold": {"moonlight": m,
                                               "zero_two": z}}})
                else "✗ engine offline")
    if key == "semantic":
        on = val != "on"
        return f"semantic vad {'on' if on else 'off'} ✓" if _post(
            "/config", {"vad": {"semantic_enabled": on}}) else "✗ engine offline"
    if key == "vad_sil":
        v = cyc(val.rstrip("s"), 0.3, 3.0, 0.1)
        return f"vad silence {v:.1f}s ✓" if _post(
            "/config", {"vad": {"silence_threshold": v}}) else "✗ engine offline"
    if key == "bi_rms":
        v = cyc(val, 0.02, 0.20, 0.01)
        return f"barge-in rms {v:.2f} ✓" if _post(
            "/config", {"barge_in": {"rms_threshold": v}}) else "✗ offline"
    if key == "backchannel":
        on = val != "on"
        return f"backchannels {'on' if on else 'off'} ✓" if _post(
            "/config", {"backchannel": {"enabled": on}}) else "✗ offline"
    if key == "aec":
        on = val != "on"
        return f"aec {'on' if on else 'off'} ✓" if _post(
            "/config", {"aec": {"enabled": on}}) else "✗ engine offline"
    if key == "llm_mode":
        nxt = {"local": "omni", "omni": "both", "both": "local"}.get(
            val, "both")
        with open("/tmp/starlight_voice_mode", "w") as f:
            f.write(nxt)
        return f"llm mode → {nxt} ✓"
    if key == "asr_device":
        # cycle gpu → cpu → off → gpu. Units are mutually exclusive
        # (parakeet-cpu Conflicts= parakeet-asr) — one start does the swap.
        nxt = {"gpu": "cpu", "cpu": "off", "off": "gpu"}.get(val, "gpu")
        subprocess.run(["systemctl", "--user", "stop", "parakeet-asr",
                        "parakeet-cpu"], capture_output=True)
        if nxt != "off":
            subprocess.run(["systemctl", "--user", "start",
                            "parakeet-asr" if nxt == "gpu" else
                            "parakeet-cpu"], capture_output=True)
        return {"gpu": "asr → GPU (~2min load)",
                "cpu": "asr → CPU sherpa (~15s, 0 VRAM)",
                "off": "asr off — VRAM freed"}[nxt] + " ✓"
    if key == "llm_device":
        nxt = {"gpu": "cpu", "cpu": "off", "off": "gpu"}.get(val, "gpu")
        subprocess.run(["systemctl", "--user", "stop", "starlight-llm",
                        "starlight-llm-cpu"], capture_output=True)
        if nxt != "off":
            subprocess.run(["systemctl", "--user", "start",
                            "starlight-llm" if nxt == "gpu" else
                            "starlight-llm-cpu"], capture_output=True)
        return {"gpu": "local llm → GPU (~780MB)",
                "cpu": "local llm → CPU (0 VRAM, slower)",
                "off": "local llm off"}[nxt] + " ✓"
    if key == "tts_voices":
        on = val != "on"
        subprocess.run(["systemctl", "--user",
                        "restart" if on else "stop", "moonlight-tts"],
                       capture_output=True)
        return ("tts voices restarting (~60s) ✓" if on
                else "tts voices off — ~3GB VRAM freed ✓")
    if key == "pocket":
        on = val != "on"
        subprocess.run(["systemctl", "--user",
                        "start" if on else "stop",
                        "pocket-tts", "pocket-persona-adapter"],
                       capture_output=True)
        return f"pocket workers {'on' if on else 'off'} ✓"
    if key == "mic":
        dev = "analog" if val == "default" else "default"
        return f"mic → {dev} (voice loop restarting)" if _post(
            "/mic", {"device": dev}) else "✗ engine offline"
    if key == "test_moon":
        return ("moonlight wake fired — speak now" if _post(
            "/wake/test", {"persona": "moonlight"}) else "✗ engine offline")
    if key == "test_zt":
        return ("zero_two wake fired — speak now" if _post(
            "/wake/test", {"persona": "zero_two"}) else "✗ engine offline")
    if key == "speak_test":
        ok = _post("/chat", {"text": "say hello", "persona": "moonlight",
                             "speak": True, "wait": False})
        return "qiqi speaking — listen" if ok else "✗ engine offline"
    if key == "wake_replay":
        ok = _get("/debug/wake")
        return ("last wake replayed" if ok else "✗ engine offline")
    if key == "ui_theme":
        from ..theme import ALL_THEMES
        cur = getattr(app, "theme", "starlight") if app else "starlight"
        names = [t.name for t in ALL_THEMES]
        nxt = names[(names.index(cur) + 1) % len(names)] \
            if cur in names else names[0]
        if app is not None:  # reactive → UI thread (run() is a worker)
            app.call_from_thread(setattr, app, "theme", nxt)
        return f"ui theme → {nxt} ✓"
    if key == "refresh":
        from .. import cadence
        cadence.MS = cadence.next_ms(cadence.MS)
        if app is not None:
            cadence.after_run(key, app)
        return f"ui refresh → {cadence.MS}ms ✓"
    return f"✗ unhandled {key}"


class SettingsPage(Static):
    """F5 — every registry row, enter toggles / cycles, r re-reads."""

    can_focus = True

    def __init__(self, **kw) -> None:
        super().__init__("[b]SETTINGS[/b]\n\n  ◌ Loading live configuration…", **kw)
        self._sel = 0

    def on_show(self) -> None:
        self.refresh_rows()

    def refresh_rows(self) -> None:
        self.update("[b]SETTINGS[/b]\n\n  ◌ Loading live configuration…")
        self._reload()

    @work(thread=True, exclusive=True)
    def _reload(self) -> None:
        try:
            rows = actions(force=True)  # blocking /config + systemctl — worker thread
        except Exception as exc:
            self.app.call_from_thread(
                self.update,
                f"[b]SETTINGS[/b]\n\n  ✗ Could not load settings ({type(exc).__name__})"
                "\n\n  Press R to retry · Esc for dashboard")
            return
        if not rows:
            self.app.call_from_thread(
                self.update,
                "[b]SETTINGS[/b]\n\n  — No settings available"
                "\n\n  Press R to retry · Esc for dashboard")
            return
        out = ["[b]SETTINGS[/b] — enter toggle · tab cycle · r reload", ""]
        sec = None
        for i, (s, lbl, val, kind, _key) in enumerate(rows):
            if s != sec:
                sec = s
                out.append(f"[dim]{s}[/dim]")
            cur = "▸ " if i == self._sel else "  "
            glyph = STATUS_GLYPH["ok"] if val in ("on", "high", "gpu") else (
                STATUS_GLYPH["err"] if val in ("off", "strict") else "·")
            mark = {"toggle": " ", "cycle": "⟳", "action": "→"}[kind]
            out.append(f"{cur}{glyph} {lbl:<24} {val:>10}  {mark}")
        self.app.call_from_thread(self.update, "\n".join(out))

    def _move(self, d: int) -> None:
        self._sel = max(0, self._sel + d)  # clamp on render; count is stable
        self.refresh_rows()

    def _act(self, kind_hint: str) -> None:
        rows = actions()
        if not rows or self._sel >= len(rows):
            return
        _s, _l, _v, kind, key = rows[self._sel]
        kind = kind if kind in ("toggle", "cycle") else kind_hint
        self._do_action(key)

    @work(thread=True, exclusive=True)
    def _do_action(self, key: str) -> None:
        from . import settings
        ack = settings.run(key, app=self.app)  # blocking POST/systemctl — worker thread
        self.app.call_from_thread(self.app.flash, ack[:60])
        self.refresh_rows()

    def on_key(self, event) -> None:
        kmap = {"up": lambda: self._move(-1), "down": lambda: self._move(1),
                "enter": lambda: self._act("toggle"),
                "tab": lambda: self._act("cycle"),
                "r": lambda: self.refresh_rows(),
                "escape": lambda: self.app.action_page("dash")}
        fn = kmap.get(event.key)
        if fn:
            fn()
            event.prevent_default()
