"""Desktop Attention Bridge for TUI v3 (v3.20, wave-3 #1).

When Jarvis finishes a turn, errors, or needs you while the foot window
is unfocused, fire a REAL Hyprland desktop notification straight from
curses — out-of-band to /dev/tty so it never touches curses' screen
buffer. This is Codex CLI's "never miss an agent event" pattern applied
to a voice companion.

Escape sequences used (all interpreted by the terminal, not the screen):
  - OSC 9   \\x1b]9;<msg>\\x07      iTerm2-style notification (foot implements)
  - OSC 555 \\x1b]555;<msg>\\x07    foot-specific screen flash
  - BEL     \\x07                  last-resort audible ping

Focus gating: on Hyprland we query `hyprctl activewindow` and only fire
when foot is NOT the active window (the whole point — don't shout when
you're already looking). If hyprctl is unavailable we fall back to
"always fire, debounced" so the bridge still works elsewhere.

Best-effort everywhere: a missing /dev/tty, a dead hyprctl, or a full
pipe must never kill the TUI.
"""
import json
import os
import subprocess
import time

__all__ = ["AttentionBridge"]


class AttentionBridge:
    def __init__(self, enabled=True, debounce=2.0, when="unfocused"):
        self.enabled = enabled
        self.debounce = debounce      # min seconds between fires
        self.when = when              # "unfocused" | "always"
        self._last_fire = 0.0
        self._tty_fd = None
        self._hyprctl_ok = None       # cached: is hyprctl usable?

    # ── low-level out-of-band write ─────────────────────────────────────
    def _write_tty(self, seq):
        """Write an escape sequence directly to /dev/tty, bypassing curses."""
        try:
            if self._tty_fd is None:
                self._tty_fd = os.open("/dev/tty", os.O_WRONLY)
            os.write(self._tty_fd, seq.encode("utf-8", "replace"))
        except Exception:
            pass

    # ── focus detection (Hyprland) ──────────────────────────────────────
    def _hyprctl_available(self):
        if self._hyprctl_ok is None:
            try:
                r = subprocess.run(["hyprctl", "version"],
                                   capture_output=True, timeout=1)
                self._hyprctl_ok = (r.returncode == 0)
            except Exception:
                self._hyprctl_ok = False
        return self._hyprctl_ok

    def _foot_focused(self):
        """True if a foot window is the active Hyprland window.

        Returns True (assume focused → stay quiet) when focus can't be
        determined, so an unknown state never spams the desktop.
        """
        if not self._hyprctl_available():
            return True
        try:
            out = subprocess.run(["hyprctl", "activewindow", "-j"],
                                 capture_output=True, text=True,
                                 timeout=1).stdout
            info = json.loads(out)
            cls = (info.get("class") or "").lower()
            return "foot" in cls
        except Exception:
            return True

    def _should_fire(self):
        if not self.enabled:
            return False
        now = time.monotonic()
        if now - self._last_fire < self.debounce:
            return False
        if self.when == "unfocused" and self._foot_focused():
            return False              # you're looking at it — no shout
        return True

    # ── public API ──────────────────────────────────────────────────────
    def notify(self, title, body=""):
        """Fire a desktop notification (OSC 9), debounced + focus-gated."""
        if not self._should_fire():
            return False
        self._last_fire = time.monotonic()
        msg = f"{title} — {body}" if body else title
        # OSC 9 (iTerm2/foot notification)
        self._write_tty(f"\x1b]9;{msg}\x07")
        return True

    def flash(self, msg=""):
        """foot-specific OSC 555 screen flash (a quick visual blink)."""
        if not self.enabled:
            return
        self._write_tty(f"\x1b]555;{msg}\x07")

    def ping(self):
        """Audible BEL fallback (always allowed, still debounced)."""
        if not self.enabled:
            return
        now = time.monotonic()
        if now - self._last_fire < self.debounce:
            return
        self._last_fire = now
        self._write_tty("\x07")

    def close(self):
        try:
            if self._tty_fd is not None:
                os.close(self._tty_fd)
                self._tty_fd = None
        except Exception:
            pass
