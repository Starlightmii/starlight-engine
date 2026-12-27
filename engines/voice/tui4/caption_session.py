"""Short-lived F8 caption lease. Owns one serial network worker, not a mic."""
from __future__ import annotations

import threading
import time
from collections.abc import Callable

# Matches the voice service's caption_session.CaptionSession default. An
# acquire may have reached the service even when no reply reached the UI.
_UNCONFIRMED_TTL = 8.0


class CaptionSession:
    def __init__(self, request: Callable, *, retry_s: float = 0.7):
        self._request = request
        self._retry = retry_s
        self._condition = threading.Condition()
        self._want = self._closed = False
        self._worker: threading.Thread | None = None
        self._parked: list[Callable] = []
        self._state = "idle"

    @property
    def state(self) -> str:
        with self._condition:
            return self._state

    def set_visible(self, want: bool, *, parked: Callable | None = None) -> None:
        with self._condition:
            if self._closed:
                return
            self._want = bool(want)
            if want:
                self._parked.clear()
                if self._state == "idle":
                    self._state = "linking"
            elif parked:
                self._parked.append(parked)
            if self._worker is None:
                if not want and not parked:
                    return
                self._worker = threading.Thread(target=self._run, daemon=True,
                                                name="starlight-f8-captions")
                self._worker.start()
            self._condition.notify_all()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._want = False
            self._parked.clear()
            self._condition.notify_all()

    def _run(self) -> None:
        token = None
        due = expires = uncertain_until = 0.0
        while True:
            callbacks = []
            with self._condition:
                want, closed = self._want, self._closed
                now = time.monotonic()
                if not token and now < uncertain_until:
                    if closed:
                        return
                    # We have no token with which to release this possible
                    # lease. Don't replay acquire or hand off early.
                    self._state = "unavailable" if want else "parking"
                    self._condition.wait(timeout=uncertain_until - now)
                    continue
                if token and now >= expires:
                    token = None
                if not want and not token:
                    self._state = "idle"
                    if closed:
                        return
                    callbacks, self._parked = self._parked, []
                    if not callbacks:
                        self._condition.wait()
                        continue
                elif not want:
                    action = "release"
                    self._state = "parking"
                elif now >= due:
                    action = "renew" if token else "acquire"
                else:
                    self._condition.wait(timeout=due - now)
                    continue
            if callbacks:
                for callback in callbacks:
                    try:
                        callback()
                    except Exception:
                        pass
                continue
            try:
                reply = self._request(action, token)
                if not isinstance(reply, dict) or reply.get("status") != "ok":
                    raise ValueError("Caption lease was not acknowledged")
                if action == "release":
                    token = None
                    due = expires = 0.0
                    continue
                if action == "acquire":
                    new = reply.get("token")
                    if not isinstance(new, str) or not new or len(new) > 128:
                        raise ValueError("Caption lease did not return a token")
                    token = new
                raw = reply.get("ttl_s", 8)
                ttl = float(raw) if type(raw) in (float, int) and 3 <= raw <= 20 else 8.0
                now = time.monotonic()
                expires, due = now + ttl, now + min(2.5, ttl / 3)
                with self._condition:
                    self._state = "active" if self._want else "parking"
            except Exception:
                now = time.monotonic()
                due = now + self._retry
                if action == "acquire" and not token:
                    uncertain_until = now + _UNCONFIRMED_TTL
                with self._condition:
                    self._state = "unavailable" if self._want else "parking"
                    # Unsure release? Wait for expiry, never start the bench
                    # concurrently with a caption session the server may own.
                    delay = min(self._retry, max(0.05, expires - now)) if token else self._retry
                    if self._want == want and self._closed == closed:
                        self._condition.wait(timeout=delay)
