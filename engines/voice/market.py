"""Market awareness — crypto prices for Starlight (GOAL.md Workstream G).

Free, no API key: CoinGecko simple price endpoint. Cached 5 min.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.request

logger = logging.getLogger("market")

URL = ("https://api.coingecko.com/api/v3/simple/price"
       "?ids=bitcoin,ethereum,solana&vs_currencies=usd,inr&include_24hr_change=true")
CACHE_TTL_S = 5 * 60
_cache: dict = {"ts": 0.0, "data": {}}


def _get_json(url: str, timeout: float = 8.0):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Moonlight)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def get_prices(force: bool = False) -> dict:
    now = time.time()
    if not force and _cache["data"] and now - _cache["ts"] < CACHE_TTL_S:
        return _cache["data"]
    try:
        data = _get_json(URL)
        if data:
            _cache["ts"] = now
            _cache["data"] = data
            return data
    except Exception as e:
        logger.warning(f"market: fetch failed: {str(e)[:60]}")
    return _cache["data"]


def _fmt(n) -> str:
    try:
        n = float(n)
        if n >= 1000:
            return f"{n:,.0f}"
        return f"{n:,.2f}"
    except Exception:
        return str(n)


def market_summary() -> str:
    """Spoken-ready crypto summary (USD + INR)."""
    d = get_prices()
    if not d:
        return "I couldn't reach the market data right now."
    parts = []
    names = {"bitcoin": "Bitcoin", "ethereum": "Ethereum", "solana": "Solana"}
    for cid, label in names.items():
        info = d.get(cid)
        if not info:
            continue
        usd = _fmt(info.get("usd"))
        inr = _fmt(info.get("inr"))
        chg = info.get("usd_24h_change")
        chg_s = f", {'up' if chg >= 0 else 'down'} {abs(chg):.1f}% today" if chg is not None else ""
        parts.append(f"{label} at ${usd} ({inr} rupees{chg_s})")
    if not parts:
        return "I couldn't read any prices."
    return "Market: " + "; ".join(parts) + "."


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    print(json.dumps(get_prices(), indent=1)[:300])
    print("\nSUMMARY:", market_summary())
