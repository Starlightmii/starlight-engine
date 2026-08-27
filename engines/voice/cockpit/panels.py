"""Panels — VITALS / LATENCY / PERFORMANCE / EVENTS / TRANSCRIPT.

Design rules enforced here:
  - Strong hierarchy: primary panel = strongest border, secondary lighter,
    tertiary = minimal separators. Implemented via border styles.
  - No giant empty cards: panels collapse to a waiting state when they
    have no useful data ("waiting for next turn").
  - No duplicated metrics: each metric lives in exactly one panel.
  - Event stream deduplicates heartbeats/keepalives and groups repeats
    (HEARTBEAT x12), showing important events individually.
"""
import time

from .state import State

# ── border hierarchy ─────────────────────────────────────────────────────
# (tl, tr, bl, br, h, v) tuples; primary heaviest, tertiary lightest.
BORDER_PRIMARY = ("╭", "╮", "╰", "╯", "─", "│")
BORDER_SECONDARY = ("┌", "┐", "└", "┘", "─", "│")
BORDER_TERTIARY = ("", "", "", "", "·", " ")


def draw_frame(win, reg, title, border, title_level=2):
    """Draw a panel frame. Returns the interior (x, y, w, h)."""
    tl, tr, bl, br, h, v = border
    x, y, w, hgt = reg.x, reg.y, reg.w, reg.h
    if w < 4 or hgt < 2:
        return None
    # top/bottom edges
    if h:
        try:
            win.hline(y, x + 1, h, w - 2)
            if hgt > 1:
                win.hline(y + hgt - 1, x + 1, h, w - 2)
        except Exception:
            pass
    # corners
    for cy, cx, ch in ((y, x, tl), (y, x + w - 1, tr),
                       (y + hgt - 1, x, bl), (y + hgt - 1, x + w - 1, br)):
        if ch:
            try:
                win.put(cx, cy, ch, title_level)
            except Exception:
                pass
    # vertical edges
    if v:
        for yy in range(y + 1, y + hgt - 1):
            try:
                win.put(x, yy, v, 1)
                win.put(x + w - 1, yy, v, 1)
            except Exception:
                pass
    # title
    if title and w > len(title) + 4:
        tx = x + 2
        for k, ch in enumerate(title):
            try:
                win.put(tx + k, y, ch, title_level)
            except Exception:
                pass
    return (x + 1, y + 1, w - 2, hgt - 2)


def _putline(win, x, y, text, level, maxw):
    # pad to the allocated width so a shrinking value erases its stale tail
    s = text[:maxw]
    s = s + " " * (maxw - len(s))
    for k, ch in enumerate(s):
        try:
            win.put(x + k, y, ch, level if ch != " " else 0)
        except Exception:
            pass


def _bar(win, x, y, frac, width, level=2, fill="█", empty="·"):
    n = int(max(0.0, min(1.0, frac)) * width)
    _putline(win, x, y, fill * n + empty * (width - n), level, width)


def _fmt_mb(mb):
    if mb is None:
        return "—"
    if mb >= 1024:
        return f"{mb/1024:.2f}G"
    return f"{int(mb)}M"


# ── VITALS ───────────────────────────────────────────────────────────────
def draw_vitals(win, reg, snap, focused):
    border = BORDER_PRIMARY if focused else BORDER_SECONDARY
    inner = draw_frame(win, reg, "VITALS", border, 4 if focused else 2)
    if not inner:
        return
    x, y, w, h = inner
    gpu = snap.get("gpu") or {}
    sysmon = snap.get("sysmon") or {}
    snapshot = sysmon.get("snapshot") or {}
    mem = snapshot.get("memory") or {}

    util = gpu.get("util_pct")
    vram_u = gpu.get("vram_used_mb")
    vram_t = gpu.get("vram_total_mb")
    temp = gpu.get("temp_c")
    power = gpu.get("power_w")
    ram_u = mem.get("used_mb") or mem.get("used")
    ram_t = mem.get("total_mb") or mem.get("total")

    row = 0

    def kv(label, value, frac=None, level=2):
        nonlocal row
        if row >= h:
            return
        _putline(win, x, y + row, label, 1, 5)
        _putline(win, x + 6, y + row, str(value), level, w - 6)
        if frac is not None and w > 16:
            _bar(win, x + 6, y + row + 1, frac, min(w - 6, 14), level)
            row += 1
        row += 1

    kv("GPU", f"{util:.0f}%" if util is not None else "—",
       (util or 0) / 100.0, 3 if (util or 0) > 70 else 2)
    if vram_u is not None and vram_t:
        kv("VRAM", f"{_fmt_mb(vram_u)}/{_fmt_mb(vram_t)}",
           vram_u / vram_t, 3 if vram_u / vram_t > 0.9 else 2)
    if ram_u is not None and ram_t:
        kv("RAM", f"{_fmt_mb(ram_u)}/{_fmt_mb(ram_t)}", ram_u / ram_t, 2)
    if temp is not None:
        kv("TEMP", f"{temp:.0f}°C", temp / 95.0, 3 if temp > 80 else 2)
    if power is not None and power > 0:
        kv("PWR", f"{power:.0f}W", power / 120.0, 1)
    # tiny GPU-util sparkline if history available
    hist = snap.get("_gpu_hist") or []
    if hist and row < h:
        spark = _sparkline([g[0] for g in hist[-16:]], 0, 100)
        _putline(win, x, y + row, spark, 1, w)
        row += 1
    # live FFT spectrum bars (cava feed) — dances to mic + TTS output
    spec = snap.get("_spectrum") or []
    if spec and row < h:
        _putline(win, x, y + row, "SPEC", 1, 5)
        bw = min(w - 6, len(spec))
        blocks = "▁▂▃▄▅▆▇█"
        bars = "".join(blocks[int(max(0, min(7, v * 7)))] for v in spec[:bw])
        _putline(win, x + 6, y + row, bars, 4, bw)


def _sparkline(vals, lo, hi):
    blocks = "▁▂▃▄▅▆▇█"
    if not vals:
        return ""
    out = []
    span = (hi - lo) or 1
    for v in vals:
        idx = int(max(0, min(7, (v - lo) / span * 7)))
        out.append(blocks[idx])
    return "".join(out)


# ── LATENCY ──────────────────────────────────────────────────────────────
STAGE_LABELS = [("wake", "WAKE"), ("verify", "VERIFY"), ("asr", "ASR"),
                ("llm_ttft", "LLM TTFT"), ("tts_first", "TTS 1st"),
                ("total", "TOTAL")]


def draw_latency(win, reg, snap, state, focused):
    border = BORDER_SECONDARY if focused else BORDER_TERTIARY
    inner = draw_frame(win, reg, "LATENCY", border, 4 if focused else 2)
    if not inner:
        return
    x, y, w, h = inner
    perf = snap.get("perf") or {}
    turns = perf.get("turns") or []
    last = turns[-1] if turns else None
    stage_ms = (last or {}).get("stage_ms") or {}

    if not last or state == State.IDLE:
        # waiting state — never a panel full of "--"
        _putline(win, x, y, "waiting for next turn", 1, w)
        if last:
            tot = last.get("total_ms")
            if tot:
                _putline(win, x, y + 1, f"last total {tot:.0f}ms", 1, w)
        return

    row = 0
    maxms = max([stage_ms.get(k, 0) for k, _ in STAGE_LABELS] + [1])
    for key, label in STAGE_LABELS:
        if row >= h:
            break
        ms = stage_ms.get(key)
        if key == "total":
            ms = last.get("total_ms")
        if ms is None:
            continue
        _putline(win, x, y + row, label, 1, 9)
        _putline(win, x + 10, y + row, f"{ms:.0f}ms", 2, 8)
        if w > 20:
            _bar(win, x + 19, y + row, ms / maxms, min(w - 19, 10), 2)
        row += 1


# ── PERFORMANCE ──────────────────────────────────────────────────────────
def draw_performance(win, reg, snap, app_metrics, focused):
    border = BORDER_SECONDARY if focused else BORDER_TERTIARY
    inner = draw_frame(win, reg, "PERFORMANCE", border, 4 if focused else 2)
    if not inner:
        return
    x, y, w, h = inner
    perf = snap.get("perf") or {}
    gpu = snap.get("gpu") or {}
    row = 0

    def kv(label, value, level=2):
        nonlocal row
        if row >= h:
            return
        _putline(win, x, y + row, label, 1, 9)
        _putline(win, x + 10, y + row, str(value), level, w - 10)
        row += 1

    kv("FPS", f"{app_metrics.get('fps', 0):.0f}", 3)
    kv("FRAME", f"{app_metrics.get('frame_ms', 0):.1f}ms", 2)
    util = gpu.get("util_pct")
    if util is not None:
        kv("GPU", f"{util:.0f}%", 2)
    vram_u, vram_t = gpu.get("vram_used_mb"), gpu.get("vram_total_mb")
    if vram_u is not None and vram_t:
        kv("VRAM", f"{_fmt_mb(vram_u)}/{_fmt_mb(vram_t)}", 2)
    avg = perf.get("avg_total_ms")
    if avg:
        kv("AVG LAT", f"{avg:.0f}ms", 2)
    turns = perf.get("turns") or []
    if turns:
        lt = turns[-1].get("total_ms")
        if lt:
            kv("LAST LAT", f"{lt:.0f}ms", 2)
    # latency sparkline
    hist = snap.get("_lat_hist") or []
    if hist and row < h:
        vals = [v for _, v in hist[-16:]]
        _putline(win, x, y + row, _sparkline(vals, 0, max(vals) * 1.2 or 1), 1, w)
        row += 1
    # debug-only render cost (shown when debug on)
    if app_metrics.get("debug"):
        kv("CELLS", app_metrics.get("changed_cells", 0), 1)
        kv("B/F", app_metrics.get("bytes_per_frame", 0), 1)
        kv("PARTS", app_metrics.get("particle_count", 0), 1)
        kv("WAVES", app_metrics.get("wave_count", 0), 1)


# ── EVENT STREAM (dedup + grouping) ─────────────────────────────────────
# Heartbeat/keepalive-ish event names that get grouped instead of spamming.
NOISY_EVENTS = {"heartbeat", "keepalive", "ping", "health", "tick",
                "sysmon", "poll", "watchdog"}

SEV_LEVEL = {"DEBUG": 1, "INFO": 2, "ACTION": 3, "SUCCESS": 3,
             "WARN": 3, "ERROR": 3}
SEV_GLYPH = {"DEBUG": "·", "INFO": "•", "ACTION": "▸", "SUCCESS": "✓",
             "WARN": "▲", "ERROR": "✗"}


class EventAggregator:
    """Deduplicates repeated events and groups them (HEARTBEAT x12)."""

    def __init__(self, maxlen=40):
        self.maxlen = maxlen
        self.items = []          # (ts, severity, name, count, msg)
        self._seen = {}

    def push(self, ts, severity, name, msg=""):
        key = name.lower()
        noisy = key in NOISY_EVENTS
        # group consecutive identical noisy events
        if self.items and self.items[-1][2].lower() == key and noisy:
            it = self.items[-1]
            self.items[-1] = (it[0], it[1], it[2], it[3] + 1, it[4])
            return
        # collapse older duplicates of the same noisy event
        if noisy:
            for i in range(len(self.items) - 1, -1, -1):
                if self.items[i][2].lower() == key:
                    it = self.items[i]
                    self.items[i] = (ts, it[1], it[2], it[3] + 1, it[4])
                    return
        self.items.append((ts, severity, name, 1, msg))
        if len(self.items) > self.maxlen:
            self.items.pop(0)


def draw_events(win, reg, aggregator, focused):
    border = BORDER_SECONDARY if focused else BORDER_TERTIARY
    inner = draw_frame(win, reg, "EVENTS", border, 4 if focused else 2)
    if not inner:
        return
    x, y, w, h = inner
    items = aggregator.items[-h:]
    if not items:
        _putline(win, x, y, "no events yet", 1, w)
        return
    for i, (ts, sev, name, count, msg) in enumerate(items):
        yy = y + i
        if yy >= y + h:
            break
        glyph = SEV_GLYPH.get(sev, "•")
        lvl = SEV_LEVEL.get(sev, 2)
        _putline(win, x, yy, glyph, lvl, 1)
        label = name.upper()
        if count > 1:
            label += f" x{count}"
        _putline(win, x + 2, yy, label, lvl, w - 2)


# ── TRANSCRIPT ───────────────────────────────────────────────────────────
def draw_transcript(win, reg, snap, focused):
    border = BORDER_SECONDARY if focused else BORDER_TERTIARY
    inner = draw_frame(win, reg, "TRANSCRIPT", border, 2)
    if not inner:
        return
    x, y, w, h = inner
    last = snap.get("last_result") or {}
    you = last.get("transcript") or last.get("you") or ""
    ai = last.get("response") or last.get("ai") or ""
    live = snap.get("live_asr") or {}
    partial = live.get("partial") or ""
    thinking = snap.get("thinking") or {}
    think_text = thinking.get("text") or ""
    think_active = bool(thinking.get("active"))

    row = 0
    if you:
        _putline(win, x, y + row, "YOU", 3, 4)
        _putline(win, x + 5, y + row, you, 2, w - 5)
        row += 1
    if partial:
        _putline(win, x, y + row, "ASR", 1, 4)
        _putline(win, x + 5, y + row, partial + "…", 1, w - 5)
        row += 1
    if think_active and think_text:
        # live LLM thinking stream — the cockpit reads the model's mind
        dots = "·" * (1 + int(time.time() * 2) % 3)
        _putline(win, x, y + row, "MIND", 4, 4)
        _putline(win, x + 5, y + row, think_text + dots, 1, w - 5)
        row += 1
    if ai:
        _putline(win, x, y + row, "AI", 3, 4)
        # wrap the response across remaining rows
        words = ai.split()
        line = ""
        for wd in words:
            if len(line) + len(wd) + 1 > w - 5:
                if row < h:
                    _putline(win, x + 5, y + row, line, 2, w - 5)
                    row += 1
                line = wd
            else:
                line = (line + " " + wd).strip()
        if line and row < h:
            _putline(win, x + 5, y + row, line, 2, w - 5)
            row += 1
    if not you and not ai and not partial and not think_text:
        _putline(win, x, y, "conversation will appear here", 1, w)


# ── SERVICES / HEALTH summary ───────────────────────────────────────────
def draw_services(win, reg, snap, focused):
    inner = draw_frame(win, reg, "SERVICES", BORDER_TERTIARY, 1)
    if not inner:
        return
    x, y, w, h = inner
    services = [("ASR", snap.get("asr")), ("LLM", snap.get("llm")),
                ("TTS", snap.get("tts"))]
    for i, (name, health) in enumerate(services):
        if i >= h:
            break
        up = bool(health)
        _putline(win, x, y + i, name, 1, 5)
        _putline(win, x + 6, y + i, "●" if up else "○", 3 if up else 1, 1)
        _putline(win, x + 8, y + i, "up" if up else "down", 2 if up else 1, w - 8)
