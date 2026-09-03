"""F6 Doctor — diagnose "she's ignoring you": real checks, no mocks.

Checks (each → OK / WARN / FAIL glyph pair per §R3.4):
  engine :8760 /health       voice loop service        capture device switch
  parakeet ASR :8765         sovits TTS :9880          pocket TTS :9890
  orchestrator :8771         HF token                  wake thresholds

§10.2: the full sweep takes ~3s → recheck renders progressively
("checking k/n — name") after every probe; no hanging blank screen.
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


def _c_engine() -> tuple[str, str]:
    h = _url("/health", 8760)
    return (OK if h else FAIL, "running" if h else
            "down — systemctl --user start starlight-voice-loop")


def _c_voice_loop() -> tuple[str, str]:
    on = _svc_active("starlight-voice-loop")
    return (OK if on else WARN, "active" if on else "inactive")


def _c_mic() -> tuple[str, str]:
    try:
        ctl = subprocess.run(["amixer", "-c", "0", "sget", "Capture"],
                             capture_output=True, text=True,
                             timeout=3).stdout
        cap = "on" if "[on]" in ctl else ("off" if ctl else "?")
    except Exception:
        cap = "?"
    return (OK if cap == "on" else WARN, f"capture {cap}")


def _c_parakeet() -> tuple[str, str]:
    p = _url("/health", 8765)
    return (OK if p else WARN,
            "up" if p else "down (ASR offline — voice loop degraded)")


def _c_sovits() -> tuple[str, str]:
    up = _port_open(9880)
    return (OK if up else WARN, "up" if up else "down")


def _c_pocket() -> tuple[str, str]:
    up = _port_open(9890)
    return (OK if up else WARN, "up" if up else "down")


def _c_orchestrator() -> tuple[str, str]:
    st = _url("/status", 8771)
    return (OK if st else WARN, "up" if st else "down")


def _c_hf_token() -> tuple[str, str]:
    have = os.path.exists(os.path.expanduser("~/.hf_token"))
    return (OK if have else WARN, "present" if have else "missing")


def _c_wake() -> tuple[str, str]:
    wake = ((_url("/stats", 8760) or {}).get("wake") or {})
    thr = (wake.get("threshold") or {})
    if thr:
        return (OK, f"moon {float(thr.get('moonlight', 0)):.2f} / "
                    f"zt {float(thr.get('zero_two', 0)):.2f}")
    return (WARN, "engine offline — unknown")


CHECKS: list[tuple[str, object]] = [
    ("voice engine :8760", _c_engine),
    ("voice-loop service", _c_voice_loop),
    ("mic capture switch", _c_mic),
    ("parakeet ASR :8765", _c_parakeet),
    ("sovits TTS :9880", _c_sovits),
    ("pocket TTS :9890", _c_pocket),
    ("orchestrator :8771", _c_orchestrator),
    ("HF token", _c_hf_token),
    ("wake thresholds", _c_wake),
]


def checks() -> list[tuple[str, str, str]]:
    """(status glyph, name, detail) — every value from the live machine."""
    return [(fn(), name, detail)  # type: ignore[misc]
            for name, fn in CHECKS]


class DoctorPage(Static):
    """F6 — r re-runs, esc back to dash."""

    can_focus = True

    def __init__(self, **kw) -> None:
        super().__init__("", **kw)

    def on_show(self) -> None:
        self.recheck()

    @work(thread=True, exclusive=True)
    def recheck(self) -> None:
        rows: list[tuple[str, str, str]] = []
        n = len(CHECKS)
        for i, (name, fn) in enumerate(CHECKS):
            self.app.call_from_thread(
                self.update, f"[b]DOCTOR[/b] — checking {i + 1}/{n} "
                             f"· {name} …\n\n"
                             + "\n".join(f"  {g}  {nm:<24} {d}"
                                         for g, nm, d in rows))
            try:
                glyph, detail = fn()  # type: ignore[operator]
            except Exception as e:  # a probe must never kill the sweep
                glyph, detail = WARN, f"probe error: {type(e).__name__}"
            rows.append((glyph, name, detail))
        bad = sum(1 for g, _n, _d in rows if g == FAIL)
        warn = sum(1 for g, _n, _d in rows if g == WARN)
        head = ("[b]DOCTOR[/b] — "
                + (f"{bad} fail, {warn} warn" if bad or warn
                   else "all clear") + "\n\n")
        body = "\n".join(f"  {g}  {n_:<24} {d}" for g, n_, d in rows)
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
