"""store — ONE poller, ONE truth, ONE age stamp for the whole TUI (L0).

Root cause this module exists to kill: the header-versus-page
disagreement family (F2, F6 "up" beside a crit log, F8 body/header)
was never a glyph bug. Six independent schedulers probed the engine on
six different clocks, so "asr up" in the topbar and "asr down" in a page
were both truthful readings of two different moments. Worse, the 5s
health interval was registered inside _set_size_mode() — which on_resize
calls — so every terminal resize added another poller.

Here instead:
  * exactly one poller (app._poll_loop, a single worker thread)
  * one snapshot dict of Metrics, published under a lock
  * every metric carries {value, source, fetched_at} so a reader can
    always answer "what is this, who measured it, how long ago"
  * unmeasured is None — NEVER 0, never a bare "ms". Pages render
    "n/a" through .text()/.num(), so a stale value cannot masquerade
    as a fresh zero (the standing F1/F6/F7 lie).

Cadence: cadence.MS is the only knob. The loop ticks at the UI cadence
and each endpoint has its own floor, so /stats lands ~1x/s instead of
the ~6x/s the six page timers produced, while a 0.25s UI cadence still
repaints smoothly off cached state.

Blocking model: refresh() does HTTP with urllib (blocking). It runs ONLY
inside the poller worker thread or a page's own @work(thread=True). The
UI thread only ever calls get()/metric()/text() — dictionary reads.
"""
from __future__ import annotations
import os

import contextlib
import math
import threading
import time
from collections import namedtuple
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from .engine import ENGINE, EngineOffline

# ── endpoint floors (seconds between fetches) ───────────────────────
# Not poll rates: floors. The loop may tick faster (UI cadence) without
# re-fetching a key until its floor lapses.
FLOOR = {
    "health": 1.5,      # :8760 /health — core-up verdict + api_ms
    "providers": 2.0,   # saved next-turn route, independent of last task
    "stats": 0.9,       # :8760 /stats — telemetry blob everything reads
    "voice_diagnostics": 3.0,  # audio-only diagnostics, shared by F1/F4/F6
    "perf": 4.0,        # /perf — per-turn stage_ms + end-to-end total
    "sysmon": 4.0,      # /sysmon — disk/ram/swap/load + service states
    "timeline": 1.8,    # /timeline — event wall / turn grouping
    "events": 1.8,      # /events — ring buffer (chat + dash feed)
    "whoami": 90.0,     # identity, effectively static
    # L0: these three were polled by individual pages at the
    # page cadence (chat/dash/doctor each hit them on their own
    # clock). The single poller owns them now, floored like the
    # rest — one fetch per endpoint, not one per page.
    "vad_debug": 2.0,   # /debug/wake — background interval without a visible meter
    "tts_playing": 1.0, # /tts/playing — speaking indicator
    "heartbeat": 5.0,   # /heartbeat — doctor's engine view
    # heavyweight / on-demand (fetched by ensure(), not the loop)
    "skills": 30.0, "tools": 60.0, "agents": 12.0, "memory": 20.0,
}

# Keys the loop owns. Heavy ones (skills 527 entries, tools, agents) are
# NOT polled — a page fetches them with ensure() while it is on screen.
_POLLED = ("health", "providers", "stats", "perf", "sysmon", "timeline", "events")

Metric = namedtuple("Metric", "value source t")


def route_info(value: object) -> tuple[str, bool, int | None]:
    """A display label and loopback check. Keep paths, queries and credentials private."""
    try:
        url = urlsplit(str(value or ""))
        if url.scheme not in ("http", "https", "ws", "wss") or not url.hostname:
            return "route unknown", False, None
        host, port = url.hostname.lower(), url.port
        label = f"[{host}]" if ":" in host else host
        if port is not None:
            label += f":{port}"
        return label, host in ("localhost", "127.0.0.1", "::1"), port
    except (TypeError, ValueError):
        return "route unknown", False, None


def speech_route(stats):
    """The open stream keeps its original ASR route until it finishes."""
    stream = stats.get("live_asr") or {}
    if isinstance(stream, dict) and stream.get("active") is True:
        backend = stream.get("active_stream_backend") or stats.get("asr_active_backend") or stream.get("backend")
        endpoint = stream.get("endpoint") or stats.get("asr_active_endpoint")
        if backend or endpoint:
            return backend, endpoint
    return stats.get("asr_backend"), stats.get("asr_endpoint")


def service_ports(stats):
    """Return the configured ASR and speech ports, including pre-selector payloads."""
    ports = stats.get("ports")
    keys = {str(key) for key in ports} if isinstance(ports, dict) else set()
    backend, _ = speech_route(stats)
    legacy = backend == "legacy" or (not backend and "8780" not in keys and "8765" in keys)
    kokoro = (not stats.get("tts_backend") and "9880" not in keys and "9881" in keys)
    return (8765 if legacy else 8780, 9881 if kokoro else 9880)


def alternate_route(stats, port):
    """Return the selected host if the default socket cannot describe this route."""
    if port in (8765, 8780):
        _, endpoint = speech_route(stats)
    elif port in (9880, 9881):
        endpoint = stats.get("tts_endpoint")
    elif port in (8081, 20128):
        activity = stats.get("activity")
        provider = activity.get("provider") if isinstance(activity, dict) else None
        if not isinstance(provider, dict):
            return None
        if port == 8081:
            local = provider.get("local") or (provider if provider.get("provider") == "local" else {})
            endpoint = local.get("base_url") if isinstance(local, dict) else None
        else:
            endpoint = provider.get("base_url") if provider.get("provider") == "cloud" else None
    else:
        return None
    if not endpoint:
        return None
    label, loopback, actual_port = route_info(endpoint)
    return None if loopback and actual_port == port else label


def port_measurement(ports, port):
    """None means the latest report has no usable measurement for this port."""
    if isinstance(ports, dict):
        value = ports.get(str(port), ports.get(int(port)))
        if type(value) is bool:
            return value
    return None


def service_port_state(stats, port):
    """Interpret a single observed port the same way on F1 and F6."""
    asr, tts = service_ports(stats)
    power = stats.get("power") or {}
    component = {asr: "stt", tts: "tts", 8081: "llm"}.get(port)
    up = port_measurement(stats.get("ports"), port)
    if up is None or (component and power.get("transitioning")):
        return "unknown"
    if component and (power.get("components") or {}).get(component) is False:
        return "warn" if up else "standby"
    if up:
        return "ok"
    if (alternate_route(stats, port)
            or port in (8765, 8766, 8780, 9880, 9881, 9890) and not component
            or port == 20128 and stats.get("llm_mode") == "local"):
        return "standby"
    return "down"


class Store:
    """Single source of truth. Thread-safe: worker writes, UI reads."""

    def __init__(self) -> None:
        self._m: dict[str, Metric] = {}
        self._lock = threading.Lock()
        self._provider_poll_lock = threading.Lock()
        self._provider_epoch = 0
        self._provider_writes = 0
        self._retired_instances: dict[str, list[str]] = {}
        self._next: dict[str, float] = {}     # monotonic gate per endpoint
        self.hits: dict[str, int] = {}        # fetch counter (tests assert)
        self.meter_until = 0.0                # renewed by a visible, animated orb
        self._meter_retry = 0.0
        self.why = ""                         # "offline (2.0s /health)"
        self.t0 = time.time()                 # store birth = session clock
        self._gen = 0                         # bumped per refresh (watch)

    # ── reads (UI thread) ───────────────────────────────────────────
    def metric(self, key: str) -> Metric:
        """Always a Metric — t==0.0 means never measured."""
        return self._m.get(key, Metric(None, "", 0.0))

    def get(self, key: str, default: Any = None) -> Any:
        v = self.metric(key).value
        return default if v is None else v

    def has(self, key: str) -> bool:
        """Measured AND non-None. The reconcile predicate."""
        return self.metric(key).value is not None

    def age(self, key: str) -> float:
        t = self.metric(key).t
        return math.inf if not t else time.monotonic() - t

    def sample_age(self, key: str) -> float:
        """Age of the response and its server sample, whichever is older."""
        age = self.age(key)
        value = self.get(key)
        meta = value.get("telemetry") if isinstance(value, dict) else None
        stamp = meta.get("generated_at") if isinstance(meta, dict) else None
        if isinstance(stamp, str):
            try:
                age = max(age, time.time() - datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
            except (ValueError, OverflowError, OSError):
                pass
        return age

    def gpu_age(self, stats=None) -> float:
        """Include both the driver sampling delay and dashboard transport age."""
        stats = self.get("stats") if stats is None else stats
        if not isinstance(stats, dict) or self.get("core_up") is False:
            return math.inf
        gpu = stats.get("gpu") or {}
        age = gpu.get("sample_age_s", stats.get("resource_age_s", 0))
        if type(age) not in (int, float) or not math.isfinite(age) or age < 0:
            return math.inf
        return self.sample_age("stats") + age

    def providers_status(self) -> str:
        if self.get("providers_connected") is False:
            return "disconnected"
        if not self.has("providers"):
            return "unavailable"
        return "stale" if self.sample_age("providers") > 6 else "live"

    def live_llm_mode(self) -> str | None:
        """Use the configured next-turn route, then a fresh coordinator observation."""
        if self.providers_status() == "live":
            mode = (self.get("providers") or {}).get("mode")
            if mode in ("local", "both", "omni"):
                return mode
        if self.get("core_up") and self.sample_age("stats") <= 6:
            mode = (self.get("stats") or {}).get("llm_mode")
            if mode in ("local", "both", "omni"):
                return mode
        return None

    def text(self, key: str, fmt: str = "{:.0f}",
             unit: str = "", na: str = "n/a") -> str:
        """The reconcile invariant in one call: unmeasured renders na.

        `unit` is appended only when a value exists, so a bare "0" can
        never be written by a caller that forgot the guard."""
        v = self.metric(key).value
        if v is None:
            return na
        if isinstance(v, bool):
            return ("yes" if v else "no") + unit
        if isinstance(v, (int, float)):
            try:
                return f"{fmt.format(v)}{unit}"
            except (ValueError, TypeError):
                return f"{v}{unit}"
        return f"{v}{unit}"

    def num(self, key: str, na: float = 0.0) -> float:
        """Numeric coercion for bars/sparklines. na is an explicit,
        caller-chosen fallback — used for *geometry* only, never for a
        displayed number (that path is text())."""
        v = self.metric(key).value
        try:
            return na if v is None else float(v)
        except (TypeError, ValueError):
            return na

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {k: m.value for k, m in self._m.items()}

    @property
    def generation(self) -> int:
        """Increments on every refresh — pages watch this to repaint
        instead of owning a timer."""
        return self._gen

    # ── writes (worker thread) ──────────────────────────────────────
    def _set(self, key: str, value: Any, source: str) -> None:
        with self._lock:
            self._m[key] = Metric(value, source, time.monotonic())

    def _accept_payload(self, key: str, value: dict, source: str, *, epoch=None,
                        require_new=False) -> bool:
        """Reject delayed snapshots without making an old sample look fresh."""
        with self._lock:
            if epoch is not None and epoch != self._provider_epoch:
                return False
            before = self._m.get(key)
            old = before.value if before and isinstance(before.value, dict) else {}
            old_meta = old.get("telemetry") or {}
            meta = value.get("telemetry") or {}
            old_id, new_id = old_meta.get("instance_id"), meta.get("instance_id")
            retired = self._retired_instances.setdefault(key, [])
            if new_id and new_id in retired:
                return False
            if old_id and old_id == new_id:
                a, b = old_meta.get("sequence"), meta.get("sequence")
                if isinstance(a, int) and isinstance(b, int) and (b < a or (require_new and b == a)):
                    return False
            elif old_id and new_id:
                retired.append(old_id)
                del retired[:-16]
            self._m[key] = Metric(value, source, time.monotonic())
            if key == "providers":
                self._m["providers_connected"] = Metric(True, source, time.monotonic())
            return True

    def accept_providers(self, value: dict, *, epoch=None) -> bool:
        if not isinstance(value, dict) or value.get("mode") not in ("local", "omni", "both"):
            return False
        return self._accept_payload("providers", value, "/providers", epoch=epoch)

    def provider_write_pending(self) -> bool:
        with self._lock:
            return self._provider_writes > 0

    def begin_provider_write(self) -> bool:
        with self._lock:
            if self._provider_writes:
                return False
            self._provider_epoch += 1
            self._provider_writes = 1
            self._m["provider_operation"] = Metric(
                {"pending": True, "message": "Provider request in progress…", "error": False},
                "provider editor", time.monotonic())
            return True

    def end_provider_write(self, message="", error=False) -> None:
        with self._lock:
            self._provider_writes = 0
            self._next["providers"] = 0.0
            self._m["provider_operation"] = Metric(
                {"pending": False, "message": message, "error": bool(error)},
                "provider editor", time.monotonic())

    def _due(self, key: str) -> bool:
        with self._lock:
            now = time.monotonic()
            if now < self._next.get(key, 0.0):
                return False
            self._next[key] = now + FLOOR.get(key, 5.0)
            return True

    def _poll_providers(self) -> None:
        if not self._provider_poll_lock.acquire(blocking=False):
            return
        try:
            with self._lock:
                epoch, writing = self._provider_epoch, self._provider_writes
            if writing or not self._hit("providers"):
                return
            try:
                value = ENGINE.providers()
                if not self.accept_providers(value, epoch=epoch):
                    return
            except EngineOffline:
                with self._lock:
                    if epoch == self._provider_epoch:
                        self._m["providers_connected"] = Metric(False, "/providers", time.monotonic())
        finally:
            self._provider_poll_lock.release()

    # ── the poller body ─────────────────────────────────────────────
    def refresh(self, force: bool = False) -> None:
        """One pass. Every endpoint is gate-checked against its floor."""
        if force:
            with self._lock:
                self._next.clear()
        self._poll_health()
        self._poll_providers()
        self._poll_stats()
        self._poll_sysmon()
        # timeline BEFORE perf: /perf turns carry no timestamp of
        # their own (engine bug, main.py:1595), so _poll_perf
        # joins real epochs from the /timeline VoiceLoopComplete
        # events. Reading it first means the join works on the
        # very first refresh, not only from the second pass on.
        self._poll_timeline()
        self._poll_perf()
        self._poll_events()
        self._poll_voice_diagnostics()
        self._poll_whoami()
        self._poll_vad_debug()
        self._poll_tts_playing()
        self._poll_heartbeat()
        self._gen += 1

    def _hit(self, key: str) -> bool:
        if self._due(key):
            self.hits[key] = self.hits.get(key, 0) + 1
            return True
        return False

    def _poll_health(self) -> None:
        if not self._hit("health"):
            return
        t0 = time.perf_counter()
        try:
            h = ENGINE.health()
            # L0: keep the RAW /health blob too — pages
            # read health.get("running") off it, the same
            # shape ENGINE.health() handed them before the
            # store existed. Only core_up/api_ms are derived.
            if not self._accept_payload("health", h, "/health"):
                return
            self._set("core_up", True, "/health")
            self._set("api_ms", int((time.perf_counter() - t0) * 1000),
                      "/health")
            self.why = ""
        except EngineOffline as e:
            self._set("core_up", False, "/health")
            self._set("api_ms", None, "/health")   # n/a — a failed probe
            self.why = str(e)                      # has no latency

    @staticmethod
    def _valid_capture(value) -> bool:
        if not isinstance(value, dict):
            return False
        meta = value.get("telemetry")
        muted, owner = value.get("mic_muted"), value.get("mic_muted_owner")
        if (not isinstance(meta, dict) or not isinstance(meta.get("instance_id"), str)
                or not meta["instance_id"] or type(meta.get("sequence")) is not int
                or type(muted) is not bool or "mic_muted_owner" not in value
                or (muted and (not isinstance(owner, str) or not owner))
                or (not muted and owner is not None)
                or not isinstance(value.get("capture", {}), dict)):
            return False
        try:
            stamp = datetime.fromisoformat(meta["generated_at"].replace("Z", "+00:00"))
            return stamp.tzinfo is not None and abs(time.time() - stamp.timestamp()) <= 6
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
            return False

    def current_capture(self, *, after=0.0):
        """Only use a recent poll that arrived after the last command."""
        metric = self.metric("stats")
        if metric.t <= after or time.monotonic() - metric.t > 6:
            return None
        return metric.value if self._valid_capture(metric.value) else None

    def refresh_capture(self):
        """Worker-only readback. Never confirm a command from a stale sample."""
        value = ENGINE.capture_status()
        if not self._valid_capture(value):
            return None
        if not self._accept_payload("stats", value, "/stats", require_new=True):
            return None
        return value

    def _poll_stats(self) -> None:
        if not self._hit("stats"):
            return
        try:
            s = ENGINE.stats()
        except EngineOffline:
            return                                  # health already said so
        if not self._accept_payload("stats", s, "/stats"):
            return
        ports = s.get("ports")
        if not isinstance(ports, dict):
            # A new snapshot without port observations supersedes old verdicts.
            for name in ("asr_up", "orchestrator_up", "tts_up", "llm_up", "omni_up"):
                self._set(name, None, "/stats ports unavailable")
        else:
            # ports present => the engine measured them. Absent key => None
            # (n/a), NEVER False: "not measured" and "down" are different
            # claims and conflating them was the F8 body/header split.
            self._set("core_up", True, "/stats")     # corroborates /health
            # ASR backend decides which measured port owns the dot: :8780 =
            # starlight-asr service (default), :8765 = legacy parakeet.
            asr_key, tts_key = service_ports(s)

            def observed(key):
                if alternate_route(s, int(key)):
                    return None
                return port_measurement(ports, key)

            self._set("asr_up", observed(asr_key),
                      f"/stats ports[{asr_key}]")
            self._set("orchestrator_up", observed("8771"),
                      "/stats ports[8771]")
            self._set("tts_up", observed(tts_key), f"/stats ports[{tts_key}]")
            # LLM reachability, measured: :8081 = starlight-llm (local
            # fallback), :20128 = omniroute (cloud). The dash pipeline
            # chip resolves local/omni/both against these — v1 parity
            # (voice_tui.make_pipeline_flow probed both) without its
            # per-render subprocess/curl cost.
            self._set("llm_up", observed("8081"), "/stats ports[8081]")
            self._set("omni_up", observed("20128"), "/stats ports[20128]")
        detected=((s.get("activity") or {}).get("provider") or {}).get("local")
        if isinstance(detected,dict):
            state=detected.get("state")
            self._set("llm_up", True if state=="ready" else False if state=="unavailable" else None,
                      "/stats activity.provider.local")
        cap = s.get("capture") or {}
        self._set("rms", cap.get("rms"), "/stats capture.rms")
        self._set("peak", cap.get("peak"), "/stats capture.peak")
        self._set("mic_device", cap.get("device_label"), "/stats capture")
        self._set("chunks_per_sec", cap.get("chunks_per_sec"), "/stats capture")
        self._set("capture_running", cap.get("running"), "/stats capture")
        vad = s.get("vad") or {}
        self._set("vad_speaking", vad.get("is_speaking"), "/stats vad")
        self._set("vad_enabled", vad.get("loaded"), "/stats vad")
        self._set("vad_confidence", vad.get("confidence"), "/stats vad")
        self._set("semantic_vad", s.get("semantic_vad"), "/stats")
        tele = s.get("vad_telemetry") or {}
        self._set("vad_telemetry", tele or None, "/stats vad_telemetry")
        self._set("vad_backend", tele.get("backend"), "/stats vad_telemetry")
        self._set("vad_model_sha", tele.get("model_sha"), "/stats")
        self._set("speech_prob", tele.get("speech_prob"), "/stats vad_telemetry")
        self._set("miss_proxy_rate", tele.get("miss_proxy_rate"), "/stats")
        self._set("false_alarm_rate", tele.get("false_alarm_proxy_rate"),
                  "/stats")
        self._set("avg_frame_ms", tele.get("avg_frame_ms"), "/stats")
        self._set("transitions_per_min", tele.get("transitions_per_min"),
                  "/stats vad_telemetry")
        wake = s.get("wake") or {}
        self._set("wake", wake or None, "/stats wake")
        thr = wake.get("threshold") or {}
        if isinstance(thr, dict):
            self._set("wake_threshold",
                      thr.get("moonlight", thr.get("zero_two")), "/stats wake")
        self._set("wake_mode", wake.get("mode"), "/stats wake")
        self._set("wake_models", wake.get("models_loaded") or None, "/stats")
        ver = s.get("verifier") or {}
        self._set("verifier", ver or None, "/stats verifier")
        self._set("verify_score", ver.get("last_score"), "/stats verifier")
        self._set("verify_threshold", ver.get("threshold"), "/stats verifier")
        lasr = s.get("live_asr") or {}
        self._set("live_asr", lasr or None, "/stats live_asr")
        self._set("asr_partial", lasr.get("last_partial"), "/stats live_asr")
        self._set("asr_final", lasr.get("last_final"), "/stats live_asr")
        self._set("asr_finish_ms", lasr.get("finish_latency_ms"), "/stats")
        self._set("asr_first_ms", lasr.get("first_partial_ms"), "/stats")
        self._set("asr_active", lasr.get("active"), "/stats live_asr")
        gpu = s.get("gpu") or {}
        self._set("gpu", gpu or None, "/stats gpu")
        self._set("vram_used_gb", gpu.get("vram_used_gb"), "/stats gpu")
        self._set("vram_total_gb", gpu.get("vram_total_gb"), "/stats gpu")
        self._set("gpu_util", gpu.get("util_pct"), "/stats gpu")
        # A device reservation cannot be spent. Only use reported free memory.
        free = gpu.get("vram_free_gb")
        self._set("vram_free_gb", free, "/stats gpu")
        kv = s.get("kv") or {}
        self._set("kv", kv or None, "/stats kv")
        self._set("kv_ctx", kv.get("ctx_applied", kv.get("ctx_target")),
                  "/stats kv")
        self._set("kv_ctx_target", kv.get("ctx_target"), "/stats kv")
        self._set("kv_pending", kv.get("pending"), "/stats kv")
        self._set("kv_full", kv.get("full"), "/stats kv")
        # at_floor is the VRAM-cliff flag the doctor predicts a crash on.
        # Engine's own kv.at_floor wins; otherwise derive from headroom.
        at_floor = kv.get("at_floor")
        if free is not None:
            at_floor = bool(at_floor or free < 0.4)              # <400MB => cliff
        self._set("vram_at_floor", at_floor, "/stats gpu+kv")
        self._set("worker_speaking", s.get("worker_speaking"), "/stats")
        self._set("persona", s.get("persona"), "/stats")
        power = s.get("power") if isinstance(s.get("power"), dict) else {}
        lock = power.get("wake_lock") if isinstance(power.get("wake_lock"), dict) else (
            s.get("wake_lock") if isinstance(s.get("wake_lock"), dict) else {})
        canvas = power.get("canvas") if isinstance(power.get("canvas"), dict) else (
            s.get("canvas") if isinstance(s.get("canvas"), dict) else {})
        self._set("active_persona", power.get("persona") or s.get("active_persona"), "/stats power")
        self._set("power_mode", power.get("power_mode") or power.get("requested_mode")
                  or s.get("power_mode"), "/stats power")
        self._set("power_transitioning", power.get("transitioning"), "/stats power")
        self._set("wake_locked", lock.get("locked"), "/stats power.wake_lock")
        self._set("wake_listener", lock.get("listener"), "/stats power.wake_lock")
        self._set("canvas", canvas or None, "/stats power.canvas")
        self._set("canvas_visible", canvas.get("visible"), "/stats power.canvas")
        self._set("canvas_mode", canvas.get("mode"), "/stats power.canvas")
        self._set("canvas_dock", canvas.get("dock"), "/stats power.canvas")
        self._set("autopilot", power.get("autopilot") or s.get("autopilot") or None,
                  "/stats power.autopilot")
        self._set("tts_engine", s.get("tts_engine"), "/stats")
        self._set("llm_mode", s.get("llm_mode"), "/stats")
        self._set("last_wake_persona", s.get("last_wake_persona"), "/stats")
        self._set("uptime_s", s.get("uptime_s"), "/stats uptime_s")

    def _poll_voice_diagnostics(self) -> None:
        if self.get("core_up") is False or not self._hit("voice_diagnostics"):
            return
        try:
            result = ENGINE.voice_diagnostics()
        except (EngineOffline, AttributeError):
            # Older engines do not expose this route; preserve last sample
            # for the cache expiry window without fabricating a measurement.
            return
        if isinstance(result, dict) and "error" not in result:
            self._set("voice_diagnostics", result, "/voice/diagnostics")

    def _poll_perf(self) -> None:
        if not self._hit("perf"):
            return
        try:
            p = ENGINE.perf()
        except EngineOffline:
            return
        self._set("perf", p, "/perf")
        if os.environ.get("TUI4_FROZEN") != "1":
            # Only the worker may touch disk. A labelled recent sample may be
            # used if there is no driver aggregate at all.
            gpu = (self.get("stats") or {}).get("gpu") or {}
            from .gpu_split import split
            self._set("gpu_history", None if gpu else split(), "logs/vram.csv")
        turns = p.get("turns") or []
        # L0.3 — the /perf ts bug, fixed on the FRONTEND because the
        # engine cannot be touched and genuinely never emits a timestamp:
        # main.py:1595 reads ev["ts"] while log_event writes
        # ev["timestamp"], and it passes a literal 0 as the default, so
        # every turn arrives with ts:0. /timeline carries the SAME
        # VoiceLoopComplete events WITH real epoch timestamps, so the
        # honest repair is to join them in order rather than fabricate.
        # "timeline" holds the RAW /timeline dict (see
        # _poll_timeline) — pull the event list out of it.
        tl_events = (self.get("timeline") or {}).get("timeline") or []
        tstamps = []
        for ev in tl_events:
            if ev.get("event") == "VoiceLoopComplete":
                tstamps.append(ev.get("timestamp"))
        if turns and tstamps and not any(t.get("ts") for t in turns):
            # align newest-last; pad from the tail if counts differ
            off = max(0, len(tstamps) - len(turns))
            for i, t in enumerate(turns):
                j = off + i
                if j < len(tstamps):
                    t["ts"] = tstamps[j]
        live = [t for t in turns if t.get("ts")]
        self._set("turns", live or None, "/perf turns (+/timeline ts)")
        self._set("turn_count", p.get("turn_count"), "/perf")
        avg_total = p.get("avg_total_ms")
        # 0 means "no completed turn", not "instant" — the F1/F6 lie class
        self._set("e2e_ms", avg_total or None, "/perf avg_total_ms")
        self._set("stage_ms", (p.get("avg_stage_ms") or None), "/perf")
        self._set("best_ms", p.get("best_total_ms") or None, "/perf")
        self._set("worst_ms", p.get("worst_total_ms") or None, "/perf")
        self._set("perf_system", p.get("system") or None, "/perf system")

    def _poll_sysmon(self) -> None:
        if not self._hit("sysmon"):
            return
        try:
            sm = ENGINE.sysmon()
        except EngineOffline:
            return
        snap = sm.get("snapshot") or {}
        # L0: keep the RAW /sysmon blob — `alerts` live on
        # it, not on the snapshot sub-dict, and doctor reads
        # sysmon.get("alerts") exactly as it did off
        # ENGINE.sysmon() before the store existed.
        self._set("sysmon", sm, "/sysmon")
        self._set("disk_pct", snap.get("disk_pct"), "/sysmon")
        self._set("disk_free_gb", snap.get("disk_free_gb"), "/sysmon")
        self._set("ram_pct", snap.get("ram_pct"), "/sysmon")
        self._set("swap_pct", snap.get("swap_pct"), "/sysmon")
        self._set("load", snap.get("load"), "/sysmon")
        self._set("services", snap.get("services") or None, "/sysmon services")
        self._set("sysmon_alerts", sm.get("alerts") or None, "/sysmon alerts")

    def _poll_timeline(self) -> None:
        if not self._hit("timeline"):
            return
        try:
            t = ENGINE.timeline()
        except EngineOffline:
            return
        # L0: keep the RAW /timeline blob (a dict with a
        # "timeline" list + "count") — pages read
        # .get("timeline") off it, the same shape
        # ENGINE.timeline() handed them before the store.
        self._set("timeline", t, "/timeline")
        self._set("timeline_count", t.get("count"), "/timeline")

    def _poll_events(self) -> None:
        if not self._hit("events"):
            return
        try:
            e = ENGINE.events()
        except EngineOffline:
            return
        # L0: keep the RAW /events blob (a dict with an
        # "events" list) — pages read .get("events") off it,
        # the same shape ENGINE.events() handed them before.
        self._set("events", e, "/events")

    def _poll_whoami(self) -> None:
        if not self._hit("whoami"):
            return
        try:
            w = ENGINE.whoami()
        except EngineOffline:
            return
        self._set("whoami", w.get("whoami"), "/whoami")
        self._set("whoami_is_starlight", w.get("is_starlight"), "/whoami")

    def meter_active(self) -> bool:
        """A short lease lets the UI disappear without leaving a fast poll running."""
        stats = self.get("stats") or {}
        now = time.monotonic()
        return (self._meter_retry <= now < self.meter_until
                and self.get("core_up") is True and self.age("stats") < 6
                and not stats.get("mic_muted") and stats.get("voice_loop_enabled") is not False
                and (stats.get("capture") or {}).get("running") is not False)

    def voice_sample(self) -> tuple[Metric, dict]:
        """Keep the stats age independent of the faster wake gate and capture meter."""
        stats = self.metric("stats")
        meter = self.metric("vad_debug")
        debug = meter.value if self.age("vad_debug") <= 6 and isinstance(meter.value, dict) else {}
        # Do not let a delayed gate response or a different runtime
        # replace the phase of a newer task. Old servers omit this metadata.
        meta = debug.get("telemetry") or {}
        base = (stats.value or {}).get("telemetry") or {}
        if meta and base and (meta.get("instance_id") != base.get("instance_id")
                or type(meta.get("sequence")) is not int or type(base.get("sequence")) is not int
                or self.sample_age("vad_debug") > .6):
            return stats, {}
        if meta and base and meta["sequence"] <= base["sequence"]:
            # /stats has no VAD gate. Keep the fresh gate for the speech
            # indicator without restoring an older task or playback state.
            return stats, debug
        capture = debug.get("capture") or {}
        if not stats.value or not capture or (stats.value.get("capture") or {}).get("running") is False:
            return stats, debug
        # A wedged PortAudio read can publish the last loud chunk indefinitely.
        age = (debug.get("vad_gate") or {}).get("mic_age_s")
        if isinstance(age, (int, float)) and age > 2:
            debug = {**debug, "vad_gate": {"is_speech": False}}
            capture = {"running": False, "rms": None, "peak": None}
        elif meter.t <= stats.t or self.age("vad_debug") > .6:
            return stats, debug
        merged = {**(stats.value.get("capture") or {}), **capture}
        value = {**stats.value, "capture": merged}
        if meta and base and meter.t > stats.t and self.sample_age("stats") <= 6:
            active = debug.get("active")
            if isinstance(active, list) and all(isinstance(row, dict) for row in active):
                value["activity"] = {**(value.get("activity") or {}), "active": active}
            if type(debug.get("playing")) is bool:
                value["live_playing"] = debug["playing"]
            if type(debug.get("post_wake")) is bool:
                value["post_wake"] = debug["post_wake"]
        return Metric(value, meter.source, meter.t), debug

    def playing(self, stats):
        if "live_playing" in stats:
            return stats["live_playing"]
        return bool(stats.get("worker_speaking") or (stats.get("barge_in") or {}).get("is_playing")
                    or self.age("tts_playing") < 4 and self.get("tts_playing"))

    def poll_voice_meter(self) -> None:
        """Same worker and endpoint as the slow poll. Never retry a failing route at 8 Hz."""
        if self.meter_active() and self.age("vad_debug") >= .125:
            self._next["vad_debug"] = 0.
            self._poll_vad_debug()

    def _poll_vad_debug(self) -> None:
        if not self._hit("vad_debug"):
            return
        try:
            v = ENGINE.vad_debug()
        except EngineOffline:
            self._meter_retry = time.monotonic() + FLOOR["vad_debug"]
            return
        if not isinstance(v, dict) or not (v.get("capture") or v.get("vad_gate")):
            self._meter_retry = time.monotonic() + FLOOR["vad_debug"]
        if isinstance(v, dict):
            self._accept_payload("vad_debug", v, "/debug/wake")

    def _poll_tts_playing(self) -> None:
        if not self._hit("tts_playing"):
            return
        try:
            playing = ENGINE.tts_playing()
        except EngineOffline:
            return
        self._set("tts_playing", bool(playing), "/tts/playing")

    def _poll_heartbeat(self) -> None:
        if not self._hit("heartbeat"):
            return
        try:
            h = ENGINE.heartbeat()
        except EngineOffline:
            return
        self._set("heartbeat", h, "/heartbeat")

    # ── on-demand fetches (page worker threads) ─────────────────────
    def ensure(self, key: str) -> Any:
        """Fetch a heavyweight endpoint if its floor has lapsed, else
        return the cached value. Called from a page's own worker — never
        the UI thread."""
        if not self._due(key):
            return self.get(key)
        fn = {
            "skills": ENGINE.skills, "tools": ENGINE.tools,
            "agents": ENGINE.agents, "memory": ENGINE.memory,
        }.get(key)
        if fn is None:
            return None
        self.hits[key] = self.hits.get(key, 0) + 1
        try:
            payload = fn()
        except EngineOffline:
            self._set(key, None, f"/{key}")
            return None
        if key == "skills":
            self._set("skills", (payload.get("skills") or None), "/skills")
            self._set("skills_count", payload.get("count"), "/skills")
        elif key == "agents":
            self._set("agents", payload or None, "/agents")
            self._set("agent_count",
                      sum(len(v) for v in payload.values())
                      if isinstance(payload, dict) else None, "/agents")
        elif key == "tools":
            self._set("tools", (payload.get("tools") or None), "/tools")
        else:
            self._set("memory", payload or None, "/memory")
            self._set("memory_msgs", payload.get("total_msgs"), "/memory")
        return self.get(key)

    # ── derived status (glyph-adjacent, one definition) ─────────────
    def status(self, key: str) -> str:
        """ok / err / idle / warn / unknown — for STATUS_GLYPH pairing.
        `unknown` is distinct from `err`: not measured is not broken."""
        m = self.metric(key)
        v = m.value
        if v is None:
            return "unknown" if m.t == 0.0 else "idle"
        if isinstance(v, bool):
            return "ok" if v else "err"
        if key in ("vram_at_floor", "kv_full"):
            return "warn" if v else "ok"
        return "ok"


STORE = Store()


# ── store-backed render_tick plumbing ───────────────────────────────
# One UI-side ticker that pages subscribe to, so a page repaints from
# cached state instead of owning an HTTP poll timer. The tick itself does
# NO blocking work.
_subs: list = []
_sub_lock = threading.Lock()


def subscribe(callback) -> None:
    with _sub_lock:
        _subs.append(callback)


def unsubscribe(callback) -> None:
    with _sub_lock, contextlib.suppress(ValueError):
        _subs.remove(callback)


def notify() -> None:
    """Called by the app ticker on the UI thread. Never from a worker."""
    for cb in list(_subs):
        with contextlib.suppress(Exception):
            cb()
