"""Panels for Starlight OS — hairline typography, no boxes.

Everything is drawn with win.put(x, y, ch, level):
    0 empty · 1 dim · 2 mid · 3 bright · 4 accent · 5 alert

Panels flank the moon: services + GPU on the left, feature toggles +
providers on the right. Selection is shown with an accent marker '▸'.
State dots pulse. Gauge bars animate toward their targets.
"""
import time

from .data import UNITS
from .control import TOGGLE_DEFS, LLM_MODES, TTS_MODES

# ── tiny drawing helpers ─────────────────────────────────────────────


def _text(win, x, y, s, level, maxw=None):
    if maxw is not None:
        s = s[:maxw]
    for k, ch in enumerate(s):
        win.put(x + k, y, ch, level if ch != " " else 0)


def _label(win, x, y, s):
    """Section label: dim caps with a trailing hairline of dots."""
    _text(win, x, y, s, 1)


def _bar(win, x, y, w, frac, level=4, dim_level=1):
    """Horizontal gauge bar: ▓ filled · ░ empty. frac clamped 0..1."""
    frac = max(0.0, min(1.0, frac))
    n = int(round(w * frac))
    for i in range(w):
        if i < n:
            win.put(x + i, y, "▓", level)
        else:
            win.put(x + i, y, "░", dim_level)


def _spark(win, x, y, w, hist, lo, hi, level=2):
    """Mini sparkline from a history list using ▁▂▃▄▅▆▇█."""
    blocks = "▁▂▃▄▅▆▇█"
    if not hist:
        for i in range(w):
            win.put(x + i, y, " ", 0)
        return
    vals = hist[-w:]
    pad = w - len(vals)
    for i in range(pad):
        win.put(x + i, y, " ", 0)
    for i, v in enumerate(vals):
        if hi <= lo:
            idx = 0
        else:
            idx = int((v - lo) / (hi - lo) * 7)
            idx = max(0, min(7, idx))
        win.put(x + pad + i, y, blocks[idx], level)


# ── SERVICES (left) ──────────────────────────────────────────────────

_UNIT_LABELS = {u: lab for u, lab in UNITS}


def draw_services(win, x, y, snap, sel_idx=None, focused=False, t=0.0):
    """Service board. Returns number of rows drawn."""
    _label(win, x, y, "SERVICES")
    units = snap.get("units") or {}
    status = snap.get("status") or {}
    services = status.get("services") or {}
    row = y + 1
    pulse = "●" if int(t * 2) % 2 == 0 else "◉"   # slow heartbeat
    for i, (unit, lab) in enumerate(UNITS):
        state = units.get(unit + ".service", "unknown")
        # engine/voice liveness also comes from HTTP probes
        if lab == "engine" and snap.get("engine_up"):
            state = "active"
        if lab == "voice" and snap.get("voice_up"):
            state = "active"
        if state == "active":
            dot, lvl, word = pulse, 4, "up"
        elif state in ("failed",):
            dot, lvl, word = "✗", 5, "failed"
        else:
            dot, lvl, word = "○", 1, "down"
        marker = "▸" if (focused and sel_idx == i) else " "
        _text(win, x, row, marker, 4)
        _text(win, x + 2, row, dot, lvl)
        _text(win, x + 4, row, f"{lab:<8}", 3 if state == "active" else 2)
        _text(win, x + 13, row, word, lvl)
        row += 1
    return row - y


# ── GPU (left, under services) ───────────────────────────────────────


def draw_gpu(win, x, y, snap, w=22):
    """GPU gauges: util / vram / temp + util sparkline."""
    _label(win, x, y, "GPU")
    res = snap.get("resources") or {}
    g = res.get("gpu") or {}
    util = g.get("util")
    temp = g.get("temp")
    used = g.get("vram_used_mb")
    total = g.get("vram_total_mb") or 6144
    row = y + 1
    bw = max(8, w - 12)

    _text(win, x, row, "util", 2)
    if util is not None:
        _bar(win, x + 5, row, bw, util / 100.0, level=4 if util > 85 else 3)
        _text(win, x + 6 + bw, row, f"{util:3d}%", 3)
    else:
        _text(win, x + 5, row, "· no data", 1)
    row += 1

    _text(win, x, row, "vram", 2)
    if used is not None:
        frac = used / total
        lvl = 5 if frac > 0.92 else (4 if frac > 0.8 else 3)
        _bar(win, x + 5, row, bw, frac, level=lvl)
        _text(win, x + 6 + bw, row, f"{used/1024:.1f}G", 3)
    else:
        _text(win, x + 5, row, "· no data", 1)
    row += 1

    _text(win, x, row, "temp", 2)
    if temp is not None:
        lvl = 5 if temp > 85 else (4 if temp > 75 else 3)
        _bar(win, x + 5, row, bw, temp / 100.0, level=lvl)
        _text(win, x + 6 + bw, row, f"{temp:3d}°", lvl)
    else:
        _text(win, x + 5, row, "·", 1)
    row += 1

    # util sparkline (last ~60 samples)
    hist = [h[0] for h in (snap.get("gpu_hist") or []) if h[0] is not None]
    if hist:
        _spark(win, x, row, w, hist, 0, 100, level=2)
        row += 1
    return row - y


# ── FEATURES (right) ─────────────────────────────────────────────────


def draw_features(win, x, y, snap, sel_idx=None, focused=False):
    """Feature toggles from master.yaml. Returns rows drawn."""
    _label(win, x, y, "FEATURES")
    toggles = snap.get("toggles") or {}
    row = y + 1
    for i, (key, lab, desc) in enumerate(TOGGLE_DEFS):
        on = bool(toggles.get(key, False))
        marker = "▸" if (focused and sel_idx == i) else " "
        _text(win, x, row, marker, 4)
        _text(win, x + 2, row, f"{lab:<14}", 3)
        if on:
            _text(win, x + 17, row, "on ", 4)
        else:
            _text(win, x + 17, row, "off", 1)
        row += 1
    return row - y


def draw_providers(win, x, y, snap, sel_idx=None, focused=False,
                   feat_count=0):
    """Provider selectors (llm / tts). sel_idx is relative to this panel."""
    providers = snap.get("providers") or {}
    row = y
    _label(win, x, row, "PROVIDERS")
    row += 1
    rows = [
        ("llm", providers.get("llm", "?"), LLM_MODES),
        ("tts", providers.get("tts", "?"), TTS_MODES),
    ]
    for i, (key, cur, modes) in enumerate(rows):
        marker = "▸" if (focused and sel_idx == i) else " "
        _text(win, x, row, marker, 4)
        _text(win, x + 2, row, f"{key:<5}", 3)
        _text(win, x + 8, row, str(cur), 4)
        # show next option hint when selected
        if focused and sel_idx == i:
            try:
                nxt = modes[(modes.index(cur) + 1) % len(modes)]
                _text(win, x + 9 + len(str(cur)), row, f" ▸ {nxt}", 2)
            except ValueError:
                pass
        row += 1
    return row - y


# ── ACTIVITY (right, under features) ─────────────────────────────────


def draw_activity(win, x, y, snap, w=26, max_rows=5):
    """Recent pipeline activity: last transcript + turn latencies."""
    _label(win, x, y, "ACTIVITY")
    row = y + 1
    last = snap.get("last_result") or {}
    transcript = (last.get("transcript") or "").strip()
    response = (last.get("response") or "").strip()
    if transcript:
        _text(win, x, row, "you", 2)
        _text(win, x + 4, row, transcript, 3, maxw=w - 4)
        row += 1
    if response:
        _text(win, x, row, "her", 4)
        _text(win, x + 4, row, response, 2, maxw=w - 4)
        row += 1
    perf = snap.get("perf") or {}
    turns = perf.get("turns") or []
    if turns:
        lat = turns[-1].get("total_ms") if isinstance(turns[-1], dict) else None
        if lat:
            _text(win, x, row, f"last turn {lat:.0f}ms", 1)
            row += 1
    if row == y + 1:
        _text(win, x, row, "· quiet", 1)
        row += 1
    return row - y


# ── MIC (left, under GPU) ────────────────────────────────────────────


def draw_mic(win, x, y, snap, w=22):
    """Live mic energy sparkline from the voice loop's VAD RMS."""
    _label(win, x, y, "MIC")
    hist = snap.get("rms_hist") or []
    row = y + 1
    if hist:
        # normalize: voice RMS is usually 0..~0.3 when speaking
        vals = [min(1.0, v / 0.25) for v in hist]
        _spark(win, x, row, w, vals, 0.0, 1.0, level=3)
        peak = max(vals[-8:]) if len(vals) >= 8 else (max(vals) if vals else 0)
        word = "voice" if peak > 0.35 else ("hum" if peak > 0.08 else "quiet")
        _text(win, x, row + 1, word, 3 if word == "voice" else 1)
        row += 2
    else:
        _text(win, x, row, "· no signal", 1)
        row += 1
    return row - y


# ── EVENTS (live SSE feed) ───────────────────────────────────────────

# glyph + level per event type
_EV_STYLE = {
    "WakeDetected":    ("◉", 4),
    "SpeakerVerified": ("✓", 3),
    "ASRCompleted":    ("“", 3),
    "LLMStarted":      ("…", 2),
    "TTSStarted":      ("♪", 4),
    "TTSFinished":     ("·", 1),
    "TurnComplete":    ("⏎", 3),
    "UserInterrupted": ("✂", 5),
    "ToggleChanged":   ("⇄", 2),
    "VramWatchdog":    ("⚠", 5),
}


def draw_events(win, x, y, feed, w=26, max_rows=6, now=None):
    """Live event feed from the engine's SSE stream. Returns rows drawn."""
    _label(win, x, y, "EVENTS")
    row = y + 1
    evs = feed.recent(max_rows) if feed else []
    if not evs:
        state = "· linking…" if (feed and not feed.connected) else "· quiet"
        _text(win, x, row, state, 1)
        return 2
    for ts, etype, detail in evs:
        glyph, lvl = _EV_STYLE.get(etype, ("·", 2))
        _text(win, x, row, glyph, lvl)
        name = etype.replace("Detected", "").replace("Completed", "") \
                    .replace("Started", "▸").replace("Finished", "▪")
        _text(win, x + 2, row, name, lvl, maxw=13)
        if detail:
            _text(win, x + 16, row, detail, 2, maxw=max(0, w - 16))
        row += 1
    return row - y


# ── SKY (real astronomy over Jaipur) ─────────────────────────────────


def draw_sky(win, x, y, sky, w=22):
    """Real sky: moon/sun position, darkness, weather, planets, stars.

    `sky` is a dict from app._sky_snapshot() — pure math, cached.
    Returns rows drawn.
    """
    _label(win, x, y, "SKY")
    row = y + 1
    if not sky:
        _text(win, x, row, "· computing…", 1)
        return 2

    dark = sky.get("darkness", 0.0)
    if dark > 0.7:
        tod, lvl = "night", 4
    elif dark > 0.2:
        tod, lvl = "twilight", 3
    else:
        tod, lvl = "day", 2
    _text(win, x, row, tod, lvl)
    _text(win, x + 10, row, f"dark {dark:.2f}", 1)
    row += 1

    m = sky.get("moon") or {}
    malt = m.get("alt_deg")
    if malt is not None:
        up = "up" if malt > 0 else "set"
        _text(win, x, row, f"☾ {up} {malt:+.0f}°", 3 if malt > 0 else 1)
        illum = m.get("illum_frac", 0)
        _text(win, x + 11, row, f"{illum*100:.0f}% lit", 2)
        row += 1
    s = sky.get("sun") or {}
    salt = s.get("alt_deg")
    if salt is not None:
        _text(win, x, row, f"☉ {salt:+.0f}°", 2 if salt > 0 else 1)
        row += 1

    wx = sky.get("weather") or {}
    if wx.get("temp_c") is not None:
        cc = wx.get("cloud_cover")
        cloud = f" · {cc*100:.0f}% cloud" if cc is not None else ""
        _text(win, x, row, f"{wx['temp_c']:.0f}°C{cloud}", 2, maxw=w)
        row += 1

    planets = sky.get("planets") or []
    if planets:
        names = " ".join(p[0][:3] for p in planets[:4])
        _text(win, x, row, f"✦ {names}", 3, maxw=w)
        row += 1
    nstars = sky.get("n_stars")
    if nstars:
        _text(win, x, row, f"· {nstars} stars up", 1)
        row += 1
    return row - y


# ── SYSTEM (host vitals) ─────────────────────────────────────────────


def draw_system(win, x, y, snap, w=22):
    """Host vitals: CPU%, load, RAM. From /proc — no subprocess."""
    _label(win, x, y, "SYSTEM")
    row = y + 1
    sysv = snap.get("system") or {}
    if not sysv:
        _text(win, x, row, "· no data", 1)
        return 2
    bw = max(8, w - 12)

    cpu = sysv.get("cpu_pct")
    _text(win, x, row, "cpu", 2)
    if cpu is not None:
        lvl = 5 if cpu > 90 else (4 if cpu > 70 else 3)
        _bar(win, x + 5, row, bw, cpu / 100.0, level=lvl)
        _text(win, x + 6 + bw, row, f"{cpu:3d}%", lvl)
    else:
        _text(win, x + 5, row, "·", 1)
    row += 1

    mem = sysv.get("mem_used_pct")
    _text(win, x, row, "ram", 2)
    if mem is not None:
        lvl = 5 if mem > 90 else (4 if mem > 75 else 3)
        _bar(win, x + 5, row, bw, mem / 100.0, level=lvl)
        gb = sysv.get("mem_used_gb")
        _text(win, x + 6 + bw, row, f"{gb:.0f}G" if gb else "", lvl)
    else:
        _text(win, x + 5, row, "·", 1)
    row += 1

    load = sysv.get("load1")
    cpus = sysv.get("cpus") or 1
    if load is not None:
        frac = min(1.0, load / cpus)
        lvl = 5 if frac > 0.9 else (4 if frac > 0.7 else 2)
        _text(win, x, row, "load", 2)
        _bar(win, x + 5, row, bw, frac, level=lvl)
        _text(win, x + 6 + bw, row, f"{load:.1f}", lvl)
        row += 1
    return row - y


# ── MIND (live LLM thinking stream) ──────────────────────────────────


def draw_mind(win, x, y, snap, w=26, t=0.0):
    """Her live thought stream from the voice loop's /thinking."""
    _label(win, x, y, "MIND")
    row = y + 1
    th = snap.get("thinking") or {}
    active = bool(th.get("active"))
    text = (th.get("text") or "").strip()
    if not text:
        text = (th.get("last_text") or "").strip()
    if active and text:
        # scroll the thought if it's wider than the panel
        maxw = w - 2
        if len(text) > maxw:
            off = int(t * 6) % max(1, len(text) - maxw + 4)
            text = text[off:off + maxw]
        _text(win, x, row, "…", 4)
        _text(win, x + 2, row, text, 3, maxw=maxw)
        row += 1
    elif text:
        _text(win, x, row, text, 1, maxw=w)
        row += 1
    else:
        _text(win, x, row, "· still", 1)
        row += 1
    return row - y


# ── AUDIO (voice pipeline internals) ─────────────────────────────────


def draw_audio(win, x, y, snap, w=22):
    """Live audio chain from /stats: input, AEC, wake, ASR, verifier."""
    _label(win, x, y, "AUDIO")
    row = y + 1
    stats = snap.get("stats") or {}
    if not stats:
        _text(win, x, row, "· loop offline", 1)
        return 2
    cap = stats.get("capture") or {}
    dev = cap.get("device_label") or "?"
    rate = (cap.get("target_rate") or 0) // 1000
    _text(win, x, row, f"in {dev} {rate}k", 2, maxw=w)
    row += 1

    aec = stats.get("aec") or {}
    vad = stats.get("vad") or {}
    aec_s = "aec✓" if aec.get("enabled") else "aec✗"
    vad_s = "voice" if vad.get("is_speaking") else "silence"
    _text(win, x, row, f"{aec_s} · {vad_s}",
          3 if vad.get("is_speaking") else 1, maxw=w)
    row += 1

    wake = stats.get("wake") or {}
    mode = wake.get("mode") or "?"
    lasr = stats.get("live_asr") or {}
    partial = (lasr.get("last_partial") or "").strip()
    if lasr.get("active") and partial:
        _text(win, x, row, f"asr▸ {partial}", 3, maxw=w)
        row += 1
    else:
        ver = stats.get("verifier") or {}
        score = ver.get("last_score")
        s = f"wake {mode}"
        if isinstance(score, (int, float)) and score > 0:
            s += f" · id {score:.2f}"
        _text(win, x, row, s, 1, maxw=w)
        row += 1
    return row - y


# ── PIPELINE (engine counters) ───────────────────────────────────────


def draw_pipeline(win, x, y, snap, w=22):
    """Lifetime pipeline counters from engine /metrics."""
    _label(win, x, y, "PIPELINE")
    row = y + 1
    met = snap.get("metrics") or {}
    counters = met.get("event_counters") or {}
    if not counters:
        _text(win, x, row, "· no data", 1)
        return 2
    wakes = counters.get("WakeDetected", 0) + counters.get("ClapWake", 0)
    turns = counters.get("TurnComplete", 0)
    ups = met.get("uptime_s") or 0
    _text(win, x, row, f"wakes {wakes}", 3)
    _text(win, x + 12, row, f"turns {turns}", 3)
    row += 1
    if ups:
        h, rem = divmod(int(ups), 3600)
        mm = rem // 60
        _text(win, x, row, f"engine up {h}h{mm:02d}m", 1)
        row += 1
    return row - y
