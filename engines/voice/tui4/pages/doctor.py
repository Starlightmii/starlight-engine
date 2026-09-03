"""F6 Doctor — diagnose "she's ignoring you": real checks, no mocks.

Checks (each → OK / WARN / FAIL glyph pair per §R3.4):
  engine :8760 /health       voice loop service        capture device present
  parakeet-asr :8765 health  sovits :9880              pocket :9890
  orchestrator :8771 /status mic ALSA controls         HF token present
Run on mount and on `r`. Values are read live — doctor never invents state.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import urllib.request

from textual import work
from textual.widgets import Static

from ..theme import STATUS_GLYPH

OK, WARN, FAIL = STATUS_GLYPH["ok"], "▲", STATUS_GLYPH["err"]


def _port_open(port: int, host: str = "127.0.0.1", t: float = 1.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=t):
            return True
    except OSError:
        return False


def _url(path: str, port: int, timeout: float = 2.0):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}",
                                    timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _svc_active(unit: str) -> bool:
    return subprocess.run(["systemctl", "--user", "is-active", unit],
                          capture_output=True,
                          text=True).stdout.strip() == "active"


def checks() -> list[tuple[str, str, str]]:
    """(status glyph, name, detail) — every value from the live machine."""
    rows: list[tuple[str, str, str]] = []

    h = _url("/health", 8760)
    rows.append((OK if h else FAIL, "voice engine :8760",
                 "running" if h else "down — systemctl --user start "
                                     "starlight-voice-loop"))

    rows.append((OK if _svc_active("starlight-voice-loop") else WARN,
                 "voice-loop service",
                 "active" if _svc_active("starlight-voice-loop") else "inactive"))

    try:
        ctl = subprocess.run(["amixer", "-c", "0", "sget", "Capture"],
                             capture_output=True, text=True, timeout=3).stdout
        cap = "on" if "[on]" in ctl else ("off" if ctl else "?")
    except Exception:
        cap = "?"
    rows.append((OK if cap == "on" else WARN, "mic capture switch", cap))

    p = _url("/health", 8765)
    rows.append((OK if p else WARN, "parakeet ASR :8765",
                 "up" if p else "down (ASR offline — voice loop degraded)"))

    rows.append((OK if _port_open(9880) else WARN, "sovits TTS :9880",
                 "up" if _port_open(9880) else "down"))

    rows.append((OK if _port_open(9890) else WARN, "pocket TTS :9890",
                 "up" if _port_open(9890) else "down"))

    st = _url("/status", 8771)
    rows.append((OK if st else WARN, "orchestrator :8771",
                 "up" if st else "down"))

    hf = os.path.expanduser("~/.hf_token")
    rows.append((OK if os.path.exists(hf) else WARN, "HF token",
                 "present" if os.path.exists(hf) else "missing"))

    wake = (( _url("/stats", 8760) or {}).get("wake") or {})
    thr = (wake.get("threshold") or {})
    if thr:
        rows.append((OK, "wake thresholds",
                     f"moon {float(thr.get('moonlight', 0)):.2f} / "
                     f"zt {float(thr.get('zero_two', 0)):.2f}"))
    else:
        rows.append((WARN, "wake thresholds", "engine offline — unknown"))
    return rows


class DoctorPage(Static):
    """F6 — r re-runs, esc back to dash."""

    can_focus = True

    def __init__(self, **kw) -> None:
        super().__init__("", **kw)

    def on_show(self) -> None:
        self.recheck()

    @work(thread=True, exclusive=True)
    def recheck(self) -> None:
        rows = checks()  # blocking IO — runs in worker thread
        bad = sum(1 for g, _n, _d in rows if g == FAIL)
        warn = sum(1 for g, _n, _d in rows if g == WARN)
        head = ("[b]DOCTOR[/b] — "
                + (f"{bad} fail, {warn} warn" if bad or warn
                   else "all clear") + "\n\n")
        body = "\n".join(f"  {g}  {n:<24} {d}" for g, n, d in rows)
        self.app.call_from_thread(self.update, head + body
                                  + "\n\n  r re-run · esc back")

    def on_key(self, event) -> None:
        if event.key == "r":
            self.update("checking…")
            self.recheck()
            event.prevent_default()
        elif event.key == "escape":
            self.app.action_page("dash")
            event.prevent_default()
