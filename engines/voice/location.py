"""Location awareness — where Starlight is (GOAL.md Workstream G).

Free, no API key: ip-api.com geolocation of the public IP. Cached 30 min.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.request

logger = logging.getLogger("location")

URL = "http://ip-api.com/json/?fields=status,city,regionName,country,isp,query,timezone"
CACHE_TTL_S = 30 * 60
_cache: dict = {"ts": 0.0, "data": {}}


def _get_json(url: str, timeout: float = 8.0):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Moonlight)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def get_location(force: bool = False) -> dict:
    now = time.time()
    if not force and _cache["data"] and now - _cache["ts"] < CACHE_TTL_S:
        return _cache["data"]
    try:
        d = _get_json(URL)
        if d.get("status") == "success":
            _cache["ts"] = now
            _cache["data"] = d
            return d
    except Exception as e:
        logger.warning(f"location: fetch failed: {str(e)[:60]}")
    return _cache["data"]


def location_summary() -> str:
    """Spoken-ready location summary."""
    d = get_location()
    if not d:
        return "I couldn't figure out where we are right now."
    city = d.get("city", "")
    region = d.get("regionName", "")
    country = d.get("country", "")
    isp = d.get("isp", "")
    ip = d.get("query", "")
    parts = []
    if city:
        parts.append(f"You're in {city}")
        if region:
            parts[-1] += f", {region}"
        if country:
            parts[-1] += f", {country}"
    if isp:
        parts.append(f"on {isp}")
    if ip:
        parts.append(f"public IP {ip}")
    return ", ".join(parts) + "." if parts else "I couldn't read the location."


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    print(json.dumps(get_location(), indent=1))
    print("\nSUMMARY:", location_summary())
