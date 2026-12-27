"""EngineClient — the ONLY transport layer between tui4 and the engine.

Contributors: pages never touch HTTP directly. Every engine surface goes
through this class so transport changes stay one-file.

Live endpoints (engines/voice/main.py DebugHandler :8760):
    GET  /health        → {status, running}            stage: pipeline up
    GET  /stats         → {capture, aec, vad, wake, command_buffer,
                          semantic_vad, live_asr, verifier, barge_in,
                          post_wake, last_wake_persona, worker_speaking}
    GET  /mic           → {current, inputs, levels{rms,peak}}
    GET  /events        → {events[{event,timestamp,data}], count}
    GET  /tts/playing   → {tts_playing}
    POST /chat          → type-to-talk {text, persona, speak, wait}

Transport hardening (2026-09-11):
    * single-flight GETs — pages poll /stats at 0.3–5s cadences from the
      UI thread AND the app/doctor worker threads; concurrent polls of
      the same URL join the in-flight call instead of stacking HTTP.
      POSTs never coalesce (every /chat body must land).
    * adaptive timeout per endpoint — max(1s, 3× median of the last 10
      successful round-trips, capped 8s), so a slow-but-alive engine
      (2.1s /stats spike) isn't marked offline at the old flat 2.0s.
    * EngineOffline carries path+elapsed: str(e) renders
      'offline (2.0s /stats)' for doctor/dash.
"""
from __future__ import annotations

import json
import secrets
import statistics
import threading
import time
import urllib.error
import urllib.request

from .. import runtime_control

BASE = "http://127.0.0.1:8760"
TIMEOUT = 2.0        # baseline until an endpoint has latency history
MIN_TIMEOUT = 1.0    # floor — offline detection stays fast
MAX_TIMEOUT = 8.0    # ceiling — a poll must never wedge a page thread
POST_CHAT_TIMEOUT = 4.0  # /chat admission can serialize behind the receipt DB
LOOKUP_TIMEOUT = 4.0     # one bounded /chat/result reconciliation read
LAT_WINDOW = 10     # successful round-trips per endpoint in the median

# P8.5: single source for the sysrow port band (display order). 8081 is
# starlight-llm (Qwen llama.cpp-cuda, offline fallback) — verified against
# the systemd unit description 2026-09-04. :8780 = starlight-asr (the P1
# streaming service, default backend); :8765 = legacy parakeet (the engine
# probes :8766 HTTP admin and reports it under the "8765" key — never
# raw-TCP the WS port; opening-handshake log spam; engines/voice/main.py).
# :8760 LAST (2026-10-17): the voice loop's own port is the one the TUI talks
# to (BASE above) and the engine's /stats `ports` map has no key for it — the
# dot is driven by the loop's /health instead (dash._port_dot), so it can't
# sit permanently dead while the whole pipeline is running.
KNOWN_PORTS = (8771, 8765, 8780, 9880, 9881, 9890, 8081, 20128,
                8760)


class EngineOffline(Exception):
    """Engine :8760 unreachable — pages must degrade, never crash.

    Carries the failing path and elapsed seconds so doctor/dash can
    render 'offline (2.0s /stats)' instead of a bare word.
    """

    def __init__(self, reason: str = "", path: str = "",
                 elapsed: float = 0.0) -> None:
        self.path = path
        self.elapsed = elapsed
        self.reason = reason
        msg = (f"offline ({elapsed:.1f}s {path})" if path
               else (reason or "engine unreachable"))
        if path and reason and reason != "engine unreachable":
            msg = f"{msg}: {reason}"
        super().__init__(msg)


# ── single-flight + adaptive-timeout transport ──────────────────────
_LOCK = threading.Lock()
_FLIGHTS: dict = {}  # url → _Flight while one GET is in the air
_LATENCY: dict = {}  # url → last LAT_WINDOW successful round-trip secs


class _Flight:
    """One in-flight GET; joiners wait on .done and share its result."""

    __slots__ = ("done", "result", "error")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result = None
        self.error: BaseException | None = None


def _timeout(url: str) -> float:
    with _LOCK:
        hist = _LATENCY.get(url)
    if not hist:
        return TIMEOUT
    # ponytail: flat 8s ceiling — genuinely slow endpoints still get
    # headroom; anything slower is offline by any reasonable standard.
    return min(MAX_TIMEOUT, max(MIN_TIMEOUT, 3.0 * statistics.median(hist)))


def _fetch(url: str, path: str, req: urllib.request.Request,
           coalesce: bool, timeout: float | None = None) -> dict:
    fly: _Flight
    join = False
    if coalesce:
        with _LOCK:
            existing = _FLIGHTS.get(url)
            if existing is None:
                fly = _Flight()
                _FLIGHTS[url] = fly  # this caller leads the request
            else:
                fly, join = existing, True
    else:
        fly = _Flight()  # POSTs always run — never coalesced
    if join:
        # .wait() is outside _LOCK (leader's finally must take it). The
        # leader's finally always fires — urlopen is timeout-bounded —
        # so this can never wedge.
        fly.done.wait()
        if fly.error is not None:
            raise fly.error
        if fly.result is not None:
            return fly.result
        # leader died on an unexpected error class; degrade, don't crash
        raise EngineOffline("transport failed", path=path)
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout or _timeout(url)) as r:
            payload = json.loads(r.read().decode())
        with _LOCK:
            hist = _LATENCY.setdefault(url, [])
            hist.append(time.perf_counter() - t0)
            del hist[:-LAT_WINDOW]
        fly.result = payload
        return payload
    except (urllib.error.URLError, TimeoutError, OSError,
            ValueError) as e:  # ValueError ⊇ JSONDecodeError
        fly.error = EngineOffline(str(e), path=path,
                                  elapsed=time.perf_counter() - t0)
        raise fly.error from e
    finally:
        fly.done.set()
        if coalesce:
            with _LOCK:
                if _FLIGHTS.get(url) is fly:
                    del _FLIGHTS[url]


def _get(path: str, base: str = BASE) -> dict:
    url = f"{base}{path}"
    return _fetch(url, path, urllib.request.Request(url), coalesce=True)


def _post(path: str, body: dict, base: str = BASE, *, request_id=None,
          timeout: float | None = None) -> dict:
    if path == "/config":
        # The voice service fences every config POST. Chat and caption
        # sessions have their own transport and must not receive this nonce.
        result = runtime_control.post_config(body, timeout=4., base_url=base)
        if "mic_muted" in body:
            changed = result["changed"]
            owner = body.get("owner") or body.get("mic_owner") or "unknown"
            lease_owner = changed.get("mic_lease_owner", changed.get("mic_muted_owner"))
            if (("mic_lease_owner" not in changed and changed.get("mic_muted") is not body["mic_muted"])
                    or "mic_muted_owner" not in changed
                    or lease_owner != (owner if body["mic_muted"] else None)):
                raise runtime_control.ControlError(
                    "The microphone lease was not acknowledged for this owner.",
                    response=result, uncertain=True)
        if "mic_user_muted" in body:
            if (result["changed"].get("mic_user_muted") is not body["mic_user_muted"]
                    or result.get("persisted") is not True):
                raise runtime_control.ControlError("Persistent microphone mute was not acknowledged.",
                                                   response=result, uncertain=True)
        return result
    req = urllib.request.Request(
        f"{base}{path}", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"X-Starlight-Request-ID":request_id} if request_id else {})}, method="POST")
    return _fetch(f"{base}{path}", path, req, coalesce=False, timeout=timeout)


class EngineClient:
    """Typed accessors over the engine's debug HTTP surface."""

    def __init__(self, base: str = BASE) -> None:
        self.base = base

    def health(self) -> dict:
        return _get("/health", self.base)

    def stats(self) -> dict:
        return _get("/stats", self.base)

    def power_status(self) -> dict:
        return runtime_control.get_json("/power/status", base_url=self.base, timeout=15.)

    def change_power(self, path: str, body: dict) -> dict:
        """Fetch a control token for one local write. Never repeat a lost request."""
        return runtime_control.post_power(path, body, base_url=self.base)

    def capture_status(self) -> dict:
        """Read after a command without joining an older in-flight stats poll."""
        return runtime_control.get_json("/stats", base_url=self.base, timeout=2.)

    def providers(self) -> dict:
        return _get("/providers", self.base)

    def vad_debug(self) -> dict:
        """GET /debug/wake — wake + vad_gate (FireRed) + vad_telemetry.

        Richer than /stats for the gate: backend literal, prob,
        speech_on/off thresholds, frame latency, chunk counters.
        """
        return _get("/debug/wake", self.base)

    def mic(self) -> dict:
        return _get("/mic", self.base)

    def events(self) -> dict:
        return _get("/events", self.base)

    def tts_playing(self) -> bool:
        return bool(_get("/tts/playing", self.base).get("tts_playing"))

    # ── self / introspection surface (B1) ────────────────────────────
    def whoami(self) -> dict:
        return _get("/whoami", self.base)

    def memory(self) -> dict:
        return _get("/memory", self.base)

    def skills(self) -> dict:
        return _get("/skills", self.base)

    def tools(self) -> dict:
        return _get("/tools", self.base)

    def agents(self) -> dict:
        return _get("/agents", self.base)

    def timeline(self) -> dict:
        return _get("/timeline", self.base)

    def caption_session(self, action: str, token: str | None = None) -> dict:
        payload = {"action": action, "owner": "tui4:stt"}
        if token is not None:
            payload["token"] = token
        return _post("/stt/session", payload, self.base)

    def voice_diagnostics(self) -> dict:
        """Audio-only timing/health; may be unavailable on older daemons."""
        return _get("/voice/diagnostics", self.base)

    def perf(self) -> dict:
        """Rolling per-turn telemetry: turns[], avg/best/worst, system.

        This is the ONLY endpoint carrying stage_ms (asr/llm_ttft/
        tts_first/first_audio) — /stats does not expose it, and
        /resources does not exist (404)."""
        return _get("/perf", self.base)

    def heartbeat(self) -> dict:
        return _get("/heartbeat", self.base)

    def sysmon(self) -> dict:
        return _get("/sysmon", self.base)

    def chat(self, text: str, persona: str = "moonlight",
             speak: bool = True, wait: bool = True) -> dict:
        ident=secrets.token_hex(16)
        try:
            result=_post("/chat", {"text":text,"persona":persona,
                                  "speak":speak,"wait":wait},self.base,
                         request_id=ident,
                         timeout=max(POST_CHAT_TIMEOUT, _timeout(f"{self.base}/chat")))
        except EngineOffline as exc:
            # A lost POST must never be resent automatically.
            exc.request_id=ident
            raise
        return {**result,"request_id":ident}

    def chat_result(self, request_id: str) -> dict:
        """Read-only reconciliation of an ambiguous /chat POST.

        Fetch a fresh control nonce (never reused), then ask the durable
        receipt ledger whether this exact request was accepted, is still
        running, or is unknown. This never re-sends the message.
        """
        ident = str(request_id or "").strip()
        if len(ident) != 32 or any(c not in "0123456789abcdef" for c in ident):
            raise ValueError("request_id must be 32 lowercase hex characters")
        try:
            permissions = runtime_control.get_json("/permissions", timeout=2.,
                                                   base_url=self.base)
        except runtime_control.ControlError as exc:
            raise EngineOffline(str(exc), path="/permissions") from exc
        token = permissions.get("control_token") if isinstance(permissions, dict) else None
        if not isinstance(token, str) or not token:
            raise EngineOffline("permissions returned no control token",
                                path="/permissions")
        path = f"/chat/result?id={ident}"
        req = urllib.request.Request(
            f"{self.base}{path}",
            headers={"Accept": "application/json",
                     "X-Starlight-Control": token}, method="GET")
        return _fetch(f"{self.base}{path}", path, req, coalesce=False,
                      timeout=LOOKUP_TIMEOUT)


ENGINE = EngineClient()


# ── switch-alert registry (2026-09-11) ──────────────────────────────
# Device switches (F5) register here; the topbar alert chip renders it
# live: "◇ asr · loading GPU… 47s". Page-set, topbar-read via the
# normal 1s/5s polls — no extra polling loop, no cross-widget calls.
ALERT: dict = {}  # {"who": "asr", "target": "GPU", "t0": epoch, "msg": str}


def set_alert(who: str, target: str, msg: str) -> None:
    ALERT.clear()
    ALERT.update({"who": who, "target": target, "t0": time.time(),
                  "msg": msg})


def clear_alert() -> None:
    ALERT.clear()


def alert_line() -> str | None:
    """Rendered alert for the topbar, or None. Stale entries (>6 min,
    i.e. a load that never finished) expire themselves."""
    a = ALERT.get("who")
    if not a:
        return None
    dt = time.time() - ALERT.get("t0", time.time())
    if dt > 360:
        clear_alert()
        return None
    mm, ss = divmod(int(dt), 60)
    clock = f"{mm}m{ss:02d}s" if mm else f"{ss}s"
    return (f"{ALERT.get('target', '?')} {a} · {ALERT.get('msg', 'loading')}"
            f"… {clock}")


def safe(fn, default):
    """Call an engine accessor; EngineOffline → `default` (UI degrades).

    Audit (2026-09-11): only EngineOffline is caught, so anything else
    propagates — including KeyboardInterrupt/SystemExit, which are
    BaseException and can never be swallowed by an `except EngineOffline`
    clause. Ctrl+C stays Ctrl+C.
    """
    try:
        return fn()
    except EngineOffline:
        return default


# ── self-check: python engines/voice/tui4/engine.py ─────────────────
def _selfcheck() -> int:  # pragma: no cover — manual hardening gate
    import http.server

    hits: list = []

    class _Slow(http.server.BaseHTTPRequestHandler):
        def _serve(self) -> None:
            hits.append(1)
            time.sleep(0.4)  # slower than any joiner's patience
            body = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _serve

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cli = EngineClient(base=f"http://127.0.0.1:{srv.server_port}")

    # 1) single-flight: 6 concurrent stats() → exactly ONE HTTP request
    bar = threading.Barrier(6)
    results: list = []

    def _poller() -> dict:
        bar.wait()
        return cli.stats()

    polls = [threading.Thread(target=lambda: results.append(_poller()))
             for _ in range(6)]
    for t in polls:
        t.start()
    for t in polls:
        t.join()
    assert len(hits) == 1, f"single-flight broken: {len(hits)} requests"
    assert all(r == {"ok": True} for r in results), results

    # 2) POSTs never coalesce — every /chat body must land
    hits.clear()
    posts = [threading.Thread(target=lambda: results.append(
        cli.chat("hi", wait=False))) for _ in range(2)]
    for t in posts:
        t.start()
    for t in posts:
        t.join()
    assert len(hits) == 2, f"POST coalesced: {len(hits)} requests"

    # 3) adaptive timeout: floor, 3× median, ceiling
    _LATENCY["u-fast"] = [0.01] * LAT_WINDOW
    _LATENCY["u-mid"] = [0.5] * LAT_WINDOW
    _LATENCY["u-slow"] = [5.0] * LAT_WINDOW
    assert _timeout("u-fast") == MIN_TIMEOUT, _timeout("u-fast")
    assert _timeout("u-mid") == 1.5, _timeout("u-mid")
    assert _timeout("u-slow") == MAX_TIMEOUT, _timeout("u-slow")
    assert _timeout("u-unknown") == TIMEOUT

    # 4) EngineOffline carries path + elapsed
    dead = EngineClient(base="http://127.0.0.1:1")
    try:
        dead.stats()
        raise AssertionError("dead engine must raise")
    except EngineOffline as e:
        assert e.path == "/stats" and e.elapsed > 0 and "/stats" in str(e)

    # 5) safe(): only EngineOffline is swallowed, never KI/SystemExit
    assert safe(lambda: dead.stats(), "dflt") == "dflt"
    for exc in (KeyboardInterrupt, SystemExit):
        try:
            safe(lambda: (_ for _ in ()).throw(exc()), "dflt")
        except exc:
            pass
        else:
            raise AssertionError(f"safe() swallowed {exc.__name__}")

    srv.shutdown()
    print("engine.py self-check: 5/5 "
          "(single-flight · POST-never-coalesced · adaptive timeout · "
          "EngineOffline(path,elapsed) · safe() audit)")
    return 0


if __name__ == "__main__":
    raise SystemExit(_selfcheck())
