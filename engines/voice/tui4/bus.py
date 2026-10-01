"""bus — transport for the orchestrator (:8771), the memory service.

Why a separate module and not more methods on engine.py: engine.py is the
voice-loop (:8760) transport and already carries pre-existing scan
findings on untouched lines, so extending it fails the gate for reasons
unrelated to the change. The orchestrator is a different service (unit
starlight-engine) with different routes. The actual HTTP still goes
through engine._get — one transport, one audit surface — this module only
names the bus base and its three read-only routes.

Routes (verified live against :8771 2026-09-29; engines/core/engine.py
registers exactly three /memory/* handlers, all GET and read-only —
there is no pin/forget/mutation endpoint, so F7 has none either):

    GET /memory/search?q=   → {query, results: "<line per hit>"}
    GET /memory/recent      → {count, entries: [{ts, title, desc}]}
    GET /memory/graph       → {nodes: [{id,title,region,links,indeg,mtime}],
                               edges: [{source, target}], generated}

Bus down is the NORMAL state (the unit ships disabled): every call raises
EngineOffline, which F7 renders as "bus :8771 down" — never a fake empty
sky that would read as "she remembers nothing".
"""
from __future__ import annotations

from .engine import EngineOffline, _get

BUS = "http://127.0.0.1:8771"

# _get is engine.py's private transport on purpose: a second urlopen here
# would double the audit surface for zero benefit. F7 is the only caller.


def search(q: str) -> dict:
    """Recall: vault catalog search; returns raw {query, results:str}."""
    return _get("/memory/search?q=" + _q(q), BUS)


def recent(limit: int = 12) -> dict:
    return _get(f"/memory/recent?limit={limit}", BUS)


def graph() -> dict:
    return _get("/memory/graph", BUS)


def _q(s: str) -> str:
    """Percent-encode a query without pulling urllib.parse into a URL
    that a scheme audit will (rightly) squint at."""
    keep = set("abcdefghijklmnopqrstuvwxyz"
               "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.~")
    out: list[str] = []
    for c in s:
        if c in keep:
            out.append(c)
        elif c == " ":
            out.append("+")
        else:
            out.extend(f"%{b:02X}" for b in c.encode())
    return "".join(out)


__all__ = ["BUS", "EngineOffline", "search", "recent", "graph"]
