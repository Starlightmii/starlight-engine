"""Real sky — Jaipur's live cloud cover + temperature from open-meteo.

No API key needed. A background thread refreshes every 10 minutes; the
UI reads .cloud_cover (0..1) and .temp_c. If the fetch fails (offline),
the values stay None and the moon falls back to her noise-driven sky.
"""
import json
import threading
import time
import urllib.request

# Jaipur, Rajasthan
LAT, LON = 26.9124, 75.7873
_URL = ("https://api.open-meteo.com/v1/forecast"
        f"?latitude={LAT}&longitude={LON}"
        "&current=cloud_cover,temperature_2m&timezone=Asia%2FKolkata")
_REFRESH_S = 600          # 10 minutes


class WeatherFeed:
    """Threaded fetcher for the real sky above Jaipur."""

    def __init__(self):
        self.cloud_cover = None     # 0..1, None = unknown (offline)
        self.temp_c = None
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                with urllib.request.urlopen(_URL, timeout=8) as r:
                    data = json.loads(r.read().decode())
                cur = data.get("current") or {}
                cc = cur.get("cloud_cover")
                if cc is not None:
                    self.cloud_cover = max(0.0, min(1.0, cc / 100.0))
                t = cur.get("temperature_2m")
                if t is not None:
                    self.temp_c = float(t)
            except Exception:
                pass                        # keep last known values
            self._stop.wait(_REFRESH_S)
