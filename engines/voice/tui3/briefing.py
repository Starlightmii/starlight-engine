"""Morning Briefing for TUI v3 (v3.21, wave-3 #3).

The iconic Jarvis morning readout: one keypress slides in a glass panel
with weather + forecast, date/moon context, system health, yesterday's
session stats, and a one-line "today's focus" you can type.

Weather comes from wttr.in (?format=j1 JSON) fetched in a background
thread and cached to disk for 1h — fully offline-tolerant (a stale cache
or a polite "offline" line is always better than a hang). Everything is
pure stdlib (urllib, json, datetime, math).
"""
import datetime
import json
import os
import threading
import time
import urllib.request

__all__ = ["Briefing"]

CACHE_FILE = "~/.hermes/starlight/tui3_weather.json"
FOCUS_FILE = "~/.hermes/starlight/tui3_brief.json"
CACHE_TTL = 3600.0          # 1 hour
CITY = "Jaipur"             # Starlight's home; override via STARLIGHT_CITY

# condition keyword → glyph (kept minimal-glass, not emoji-soup)
_COND_GLYPH = [
    ("sunny", "☀"), ("clear", "☀"),
    ("partly", "⛅"), ("cloud", "☁"), ("overcast", "☁"),
    ("rain", "🌧"), ("drizzle", "🌦"), ("shower", "🌦"),
    ("thunder", "⛈"), ("storm", "⛈"),
    ("snow", "❄"), ("sleet", "❄"), ("mist", "🌫"), ("fog", "🌫"), ("haze", "🌫"),
]


def _cond_glyph(desc):
    d = (desc or "").lower()
    for key, g in _COND_GLYPH:
        if key in d:
            return g
    return "◌"


def moon_phase():
    """(phase 0..1, glyph) — pure-stdlib lunar math, same basis as the
    topbar glyph. 0 = new moon, 0.5 = full."""
    synodic = 29.53058867
    epoch = datetime.datetime(2000, 1, 6, 18, 14, tzinfo=datetime.timezone.utc)
    now = datetime.datetime.now(datetime.timezone.utc)
    days = (now - epoch).total_seconds() / 86400.0
    phase = (days % synodic) / synodic
    glyphs = "🌑🌒🌓🌔🌕🌖🌗🌘"
    idx = int((phase + 1 / 16) * 8) % 8
    return phase, glyphs[idx]


class Briefing:
    def __init__(self, city=None):
        self.city = city or os.environ.get("STARLIGHT_CITY", CITY)
        self._weather = None          # parsed wttr dict (or None)
        self._weather_err = None
        self._fetch_thread = None

    # ── weather (cached, background, offline-tolerant) ──────────────────
    def _cache_path(self):
        return os.path.expanduser(CACHE_FILE)

    def _load_cache(self):
        try:
            with open(self._cache_path()) as f:
                blob = json.load(f)
            if time.time() - blob.get("fetched", 0) < CACHE_TTL:
                return blob.get("data")
            return blob.get("data"), True   # stale → usable as fallback
        except Exception:
            return None

    def refresh_weather(self):
        """Kick a background fetch. Returns immediately."""
        if self._fetch_thread and self._fetch_thread.is_alive():
            return
        self._fetch_thread = threading.Thread(target=self._fetch, daemon=True)
        self._fetch_thread.start()

    def _fetch(self):
        url = f"https://wttr.in/{self.city}?format=j1"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
            data = json.loads(urllib.request.urlopen(req, timeout=8).read())
            self._weather = data
            self._weather_err = None
            try:
                os.makedirs(os.path.dirname(self._cache_path()), exist_ok=True)
                with open(self._cache_path(), "w") as f:
                    json.dump({"fetched": time.time(), "data": data}, f)
            except Exception:
                pass
        except Exception as e:
            self._weather_err = str(e)

    def _weather_lines(self):
        """Render weather into briefing lines (offline-tolerant)."""
        data = self._weather
        if data is None:
            cached = self._load_cache()
            if isinstance(cached, tuple):
                data, _stale = cached
            else:
                data = cached
        if not data:
            return [f"  ◌ weather  offline ({self.city}) — will retry"]
        try:
            cur = data["current_condition"][0]
            desc = cur["weatherDesc"][0]["value"]
            g = _cond_glyph(desc)
            lines = [
                f"  {g} {self.city}  {cur['temp_C']}°C  {desc}",
                f"     feels {cur['FeelsLikeC']}°  ·  humidity {cur['humidity']}%"
                f"  ·  wind {cur['windspeedKmph']} km/h {cur['winddir16Point']}",
            ]
            # today's forecast hi/lo + sunrise/sunset
            day = data.get("weather", [{}])[0]
            astro = (day.get("astronomy") or [{}])[0]
            lines.append(
                f"     hi {day.get('maxtempC', '?')}° / lo {day.get('mintempC', '?')}°"
                f"  ·  ☀ {astro.get('sunrise', '?')} → {astro.get('sunset', '?')}")
            return lines
        except Exception:
            return [f"  ◌ weather  parse error ({self.city})"]

    # ── focus line (typed daily intention, persisted) ───────────────────
    def _focus_path(self):
        return os.path.expanduser(FOCUS_FILE)

    def get_focus(self):
        try:
            with open(self._focus_path()) as f:
                blob = json.load(f)
            today = datetime.date.today().isoformat()
            if blob.get("date") == today:
                return blob.get("focus", "")
        except Exception:
            pass
        return ""

    def set_focus(self, text):
        try:
            os.makedirs(os.path.dirname(self._focus_path()), exist_ok=True)
            with open(self._focus_path(), "w") as f:
                json.dump({"date": datetime.date.today().isoformat(),
                           "focus": text}, f)
        except Exception:
            pass

    # ── assembly ────────────────────────────────────────────────────────
    def build_lines(self, perf=None, health=None):
        """Assemble the full briefing as overlay lines."""
        now = datetime.datetime.now()
        phase, mglyph = moon_phase()
        lines = []
        lines.append(f"  {now.strftime('%A, %B %d')}  ·  {now.strftime('%H:%M')}")
        lines.append(f"  {mglyph} moon {int(phase * 100)}% through cycle")
        lines.append("")
        lines.extend(self._weather_lines())
        lines.append("")
        # session / system stats
        if perf:
            tc = perf.get("turn_count")
            turns = perf.get("turns") or []
            if turns:
                lats = [t.get("total_ms") for t in turns if t.get("total_ms")]
                if lats:
                    avg = sum(lats) / len(lats)
                    lines.append(f"  ◈ {tc if tc is not None else len(turns)} turns"
                                 f"  ·  avg latency {avg:.0f} ms")
                else:
                    lines.append(f"  ◈ {tc if tc is not None else len(turns)} turns")
            elif tc is not None:
                lines.append(f"  ◈ {tc} turns this session")
        if health:
            lines.append(f"  ◆ system  {health}")
        lines.append("")
        focus = self.get_focus()
        lines.append(f"  ➤ today's focus: {focus if focus else '(none set — /focus <text>)'}")
        return lines
