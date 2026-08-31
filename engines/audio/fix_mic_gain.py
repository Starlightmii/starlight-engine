#!/usr/bin/env python3
"""
fix-mic-gain — Set ALSA/PipeWire microphone capture gain to 56%
=============================================================
Sets capture gain on the default microphone source via PipeWire / wpctl.
Runs at session startup and exits 0 (one-shot service).

Pipeline doc says: "Mic gain: 56% via fix-mic-gain.service"

Run: python3 /home/starlight/Projects/starlight/engines/audio/fix_mic_gain.py
"""
import os
import subprocess
import sys
import time
import logging

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [mic-gain] %(levelname)s: %(message)s")
log = logging.getLogger("starlight.mic-gain")

TARGET_PCT = 56  # Per pipeline doc: capture_gain: 56
TIMEOUT_S = 10


def run(cmd, timeout=5):
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True,
                           text=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return -1, "", "TIMEOUT"
    except FileNotFoundError:
        return -1, "", "COMMAND NOT FOUND"


def set_via_wpctl():
    """PipeWire/wireplumber control — preferred on modern systems."""
    # Find default source
    rc, out, err = run("wpctl status", timeout=5)
    if rc != 0:
        return False, "wpctl not available"

    # Find Audio source object
    in_audio = False
    source_id = None
    for line in out.split("\n"):
        if "Audio" in line and "Source" not in line and "Sink" not in line and in_audio is False:
            in_audio = True
        if in_audio and ("Sources:" in line or "Source" in line):
            # Look for "  *  <id> <name>" pattern
            pass
        if in_audio and line.strip().startswith("Sources"):
            continue
    # Try a simpler approach: enumerate via pw-cli
    rc2, out2, err2 = run("pw-cli ls Node 2>/dev/null | grep -i 'input\\|source' | head -5")
    if rc2 != 0 or not out2:
        return False, "no PipeWire sources found"

    # Parse first source ID
    import re
    m = re.search(r"Node\s+\(id\s+(\d+)", out2)
    if not m:
        return False, "could not parse source id"
    sid = m.group(1)
    log.info(f"Found source id={sid}")

    # Try wpctl set-volume on the id
    target = f"{TARGET_PCT/100:.2f}"
    rc3, out3, err3 = run(f"wpctl set-volume {sid} {target}", timeout=5)
    if rc3 == 0:
        return True, f"wpctl set-volume {sid} {target} OK"
    return False, f"wpctl failed: {err3[:100]}"


def set_via_amixer():
    """ALSA fallback — amixer."""
    # Try scontrols
    rc, out, err = run("amixer scontrols 2>/dev/null")
    if rc != 0:
        return False, "amixer not available"

    controls = [s.strip() for s in out.split("\n") if "Capture" in s or "Mic" in s]
    if not controls:
        # Try the first available control
        controls = [s.strip() for s in out.split("\n") if s.strip()]

    for ctrl in controls[:3]:
        # amixer set 'Control' 56%
        rc2, out2, err2 = run(f"amixer set {ctrl.strip()} {TARGET_PCT}% unmute",
                              timeout=5)
        if rc2 == 0:
            log.info(f"amixer set '{ctrl}' to {TARGET_PCT}% OK")
            return True, f"amixer set {ctrl} to {TARGET_PCT}% OK"
        # try as numid
        rc3, out3, err3 = run(f"amixer set {ctrl.strip()} {TARGET_PCT}", timeout=5)
        if rc3 == 0:
            return True, f"amixer set {ctrl} to {TARGET_PCT} OK"

    return False, "no capture controls adjusted"


def set_via_pactl():
    """PulseAudio / PipeWire-pulse compatibility layer."""
    rc, out, err = run("pactl list sources short 2>/dev/null")
    if rc != 0:
        return False, "pactl not available"

    sources = []
    mic_source = None
    for line in out.split("\n"):
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            src_name = parts[1]
            sources.append(src_name)
            # Find the actual mic input (not .monitor)
            if ".monitor" not in src_name and "input" in src_name:
                mic_source = src_name

    if not sources:
        return False, "no pulse sources"

    # Set volume on the mic input only (skip monitor sources)
    target = f"{TARGET_PCT}%"
    for src in sources:
        if ".monitor" not in src:
            run(f"pactl set-source-volume {src} {target}", timeout=5)
            log.info(f"pactl set-source-volume '{src}' to {target} OK")

    # Set default source to the MIC INPUT (not the monitor!)
    if mic_source:
        run(f"pactl set-default-source {mic_source}", timeout=5)
        log.info(f"pactl set-default-source '{mic_source}' OK")
    elif sources:
        # Fallback: use first non-monitor source
        non_monitor = [s for s in sources if ".monitor" not in s]
        if non_monitor:
            run(f"pactl set-default-source {non_monitor[0]}", timeout=5)
            log.info(f"pactl set-default-source '{non_monitor[0]}' OK")

    return True, f"pactl adjusted mic to {target}, default={mic_source or 'fallback'}"


def enable_alsa_capture_switch():
    """CRITICAL: enable the ALSA hardware Capture Switch + set gain.

    Without this the ALC257 capture switch stays OFF and the mic stream is
    all-zeros no matter what PipeWire volume says (2026-08-16 root cause).
    Must run BEFORE the PipeWire volume steps.
    """
    rc, out, err = run("amixer -c 0 sset 'Capture' cap", timeout=5)
    if rc != 0:
        return False, f"amixer capture switch failed: {err[:80]}"
    run("amixer -c 0 sset 'Capture' 56%", timeout=5)
    run("amixer -c 0 sset 'Internal Mic Boost' 0", timeout=5)
    # Verify switch is on
    rc2, out2, _ = run("amixer -c 0 sget 'Capture'", timeout=5)
    on = "[on]" in out2
    return on, f"ALSA Capture switch {'ON' if on else 'STILL OFF'} + 56% gain"


def main():
    log.info(f"Setting mic capture gain to {TARGET_PCT}%...")

    # Step 1: enable the ALSA hardware capture switch (must be ON regardless;
    # without it the ALC257 stream is all-zeros — 2026-08-16 root cause).
    try:
        ok, msg = enable_alsa_capture_switch()
        log.info(f"ALSA capture switch: {msg}")
    except Exception as e:
        log.warning(f"ALSA capture switch step raised: {e}")

    # Step 2: PipeWire/Pulse bookkeeping (default source, PW volume levels).
    # NOTE (2026-09-01): wpctl/pactl percentages map onto the SAME ALSA control
    # and can push it to 63/63 (full-scale clipping) — they must run BEFORE the
    # authoritative ALSA step, never after.
    for fn, name in [(set_via_wpctl, "wpctl (PipeWire)"),
                     (set_via_pactl, "pactl (PulseAudio)")]:
        try:
            ok, msg = fn()
            if ok:
                log.info(f"{name}: {msg}")
            else:
                log.debug(f"{name}: {msg}")
        except Exception as e:
            log.debug(f"{name} raised: {e}")

    # Step 3: ALSA is the FINAL writer — authoritative gain the loop sees.
    # 56% of 63 = 35: clean dynamic range (rms ~0.013 ambient, 0% clipping).
    run("amixer -c 0 sset 'Capture' cap", timeout=5)
    run(f"amixer -c 0 sset 'Capture' {TARGET_PCT}%", timeout=5)
    run("amixer -c 0 sset 'Internal Mic Boost' 0", timeout=5)
    rc_v, out_v, _ = run("amixer -c 0 sget 'Capture'", timeout=5)
    if "[on]" in out_v and "56%" in out_v:
        print(f"✓ mic gain set (ALSA final): Capture on @ {TARGET_PCT}%")
        sys.exit(0)

    log.warning(f"ALSA final verification failed: {out_v[:120]}")
    print(f"⚠ mic gain verification failed (target {TARGET_PCT}%)")
    sys.exit(0)


if __name__ == "__main__":
    main()
