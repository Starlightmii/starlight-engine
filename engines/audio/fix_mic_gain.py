#!/usr/bin/env python3
"""fix-mic-gain — apply the calibrated ALSA capture gain on the laptop mic.

The Voice loop re-applies the same controls after opening a capture stream
(``mic_capture._punch_capture_gains``), because the ALC257 ignores pre-open
amixer writes. This one-shot script applies them at session startup and
verifies the hardware state. It never changes the system default source or
sink, and never touches PipeWire/Pulse source volumes: those percentages map
onto the same ALSA controls and can push the ADC into clipping.

Calibrated profile (2026-09-02 v2):
  Mic Boost 0, Internal Mic Boost 1 (+10 dB), Capture 37, Digital 120.
"""
import logging
import subprocess
import sys

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [mic-gain] %(levelname)s: %(message)s")
log = logging.getLogger("starlight.mic-gain")

CARD = "0"
# Keep in sync with engines/voice/mic_capture.py::_punch_capture_gains.
TARGET_CONTROLS = (
    ("Mic Boost", "0"),
    ("Internal Mic Boost", "1"),
    ("Capture", "37"),
    ("Digital", "120"),
)


def run(cmd, timeout=5):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return -1, "", "TIMEOUT"
    except FileNotFoundError:
        return -1, "", "COMMAND NOT FOUND"


def apply_controls():
    """Apply calibrated controls, enabling the Capture switch first."""
    rc, out, err = run(["amixer", "-c", CARD, "sset", "Capture", "cap"])
    if rc != 0:
        log.warning("amixer capture switch failed: %s", (err or out)[:100])
    for control, value in TARGET_CONTROLS:
        rc, out, err = run(["amixer", "-c", CARD, "sset", control, value])
        if rc != 0:
            log.warning("amixer %s=%s failed: %s", control, value,
                        (err or out)[:100])


def verify():
    """Return (ok, detail) after reading back the hardware controls."""
    controls = TARGET_CONTROLS + (("Capture", "cap"),)
    state = {}
    for control, _ in controls:
        rc, out, err = run(["amixer", "-c", CARD, "sget", control])
        state[control] = out if rc == 0 else (err or "<read failed>")
    capture = state.get("Capture", "")
    capture_on = "[on]" in capture
    capture_37 = "37" in capture
    internal_boost = state.get("Internal Mic Boost", "")
    internal_one = "1" in internal_boost
    ok = capture_on and capture_37 and internal_one
    detail = "Capture=%s Internal Mic Boost=%s" % (
        capture_on and "on" or "OFF",
        internal_one and "1" or internal_boost[:40],
    )
    return ok, detail


def main():
    log.info("Applying calibrated ALSA mic capture gains (defaults untouched)")
    apply_controls()
    ok, detail = verify()
    if ok:
        log.info("Mic capture gain verified: %s", detail)
        print("mic gain calibrated:", detail)
    else:
        log.warning("Mic capture gain verification failed: %s", detail)
        print("mic gain verification failed:", detail)
    # One-shot session service: report state without failing the boot unit.
    sys.exit(0)


if __name__ == "__main__":
    main()
