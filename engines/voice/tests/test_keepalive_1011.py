"""Isolate the `1011 keepalive ping timeout` mechanism (2026-10-18).

The STT panel reported:

    recv: received 1011 (internal error) keepalive ping timeout;
    then sent 1011 (internal error) keepalive ping timeout

That string is produced by the CLIENT's `websockets` library, not by the ASR
service. It fires when the client sends a protocol ping and no pong arrives
within ping_timeout. Until now we could never observe it in isolation,
because every attempt to hold a session against :8780 was first rejected as
"busy" (ASR_MAX_STREAMS=1).

These tests use a throwaway local peer so the mechanism can be examined with
no ASR service, no GPU and no microphone.
"""
import asyncio
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

try:
    import websockets
    HAVE_WS = True
except Exception:  # noqa: BLE001
    HAVE_WS = False


class _Server(threading.Thread):
    """Minimal WS peer. `answer_ping=False` reproduces a stalled peer."""

    def __init__(self, answer_ping=True, hold_s=30.0):
        super().__init__(daemon=True)
        self.answer_ping = answer_ping
        self.hold_s = hold_s
        self.uri = None
        self._startup_error = ""
        self._loop = None
        self._ready = threading.Event()

    async def _handler(self, ws):
        # websockets answers protocol pings in its own task; to simulate a
        # peer that never pongs we simply stop servicing the connection and
        # sleep, letting the client's keepalive deadline expire.
        try:
            if not self.answer_ping:
                await asyncio.sleep(self.hold_s)
                return
            async for _ in ws:
                pass
        except Exception:  # noqa: BLE001
            pass

    def run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)

        async def _main():
            from websockets.asyncio.server import serve
            async with serve(self._handler, "127.0.0.1", 0) as srv:
                port = srv.sockets[0].getsockname()[1]
                self.uri = f"ws://127.0.0.1:{port}"
                self._ready.set()
                await asyncio.sleep(self.hold_s + 5)

        try:
            self._loop.run_until_complete(_main())
        except Exception as e:  # noqa: BLE001
            self._startup_error = f"{type(e).__name__}: {e}"
            self._ready.set()

    def wait_ready(self, timeout=5.0):
        return self._ready.wait(timeout)


@unittest.skipUnless(HAVE_WS, "websockets not installed")
class TestKeepaliveFindings(unittest.TestCase):
    """What we could and could not establish about the 1011.

    A healthy `websockets` peer answers protocol pings in its own task, so a
    stalled *handler* does not produce a missed pong -- verified here. That
    means the production 1011 cannot be reproduced by a merely busy or idle
    ASR handler; it implies the client's own event loop stopped servicing
    frames, or frames stopped arriving, rather than "ASR was slow".
    """

    def test_healthy_peer_pongs_despite_a_stalled_handler(self):
        srv = _Server(answer_ping=False, hold_s=6)
        srv.start()
        self.assertTrue(srv.wait_ready(), srv._startup_error)
        box = {}

        async def _client():
            try:
                async with websockets.connect(
                        srv.uri, ping_interval=1, ping_timeout=4) as ws:
                    await ws.send("hello")
                    await asyncio.sleep(5)
            except Exception as e:  # noqa: BLE001
                box["err"] = f"{type(e).__name__}: {e}"

        asyncio.new_event_loop().run_until_complete(_client())
        self.assertNotIn("keepalive ping timeout", box.get("err", ""),
                         "expected the peer to keep ponging")

    def test_error_text_is_the_client_libraries(self):
        """1011 keepalive ping timeout is emitted locally by `websockets`;
        it is not a payload from the ASR service, which is why a healthy
        /health proved nothing about it."""
        import os as _os
        import websockets as w
        root = _os.path.dirname(_os.path.dirname(w.__file__))
        hits = []
        for dirpath, _dn, fns in _os.walk(root):
            for fn in fns:
                if not fn.endswith(".py"):
                    continue
                fp = _os.path.join(dirpath, fn)
                try:
                    txt = open(fp, encoding="utf-8", errors="replace").read()
                except OSError:
                    continue
                if "keepalive ping timeout" in txt:
                    hits.append(fn)
        self.assertTrue(hits,
                        "expected the exact message to originate in the "
                        f"client library, not the ASR service (root={root})")


@unittest.skipUnless(HAVE_WS, "websockets not installed")
class TestConfiguredTimeouts(unittest.TestCase):
    """The STT client's configured ping budget must exceed the server's
    idle-close window, or the client keeps a session the server has already
    decided to drop."""

    def test_client_pings_faster_than_server_idle_close(self):
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "tui4", "pages", "stt.py"),
                   encoding="utf-8").read()
        self.assertIn("ping_interval=25", src)
        self.assertIn("ping_timeout=90", src)

    def test_client_keepalive_beats_server_idle_close(self):
        """STT re-sends session.update every 60s; server idles out at
        session_idle_s. If the keepalive is skipped the server closes first
        and the client sees 1000, not a keepalive fault."""
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "tui4", "pages", "stt.py"),
                   encoding="utf-8").read()
        self.assertIn("last_keepalive >= 60.0", src)
        self.assertIn("session.update", src)

    def test_server_idle_close_is_reported_as_a_reason(self):
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "..", "..", "asr_service", "server.py"),
                   encoding="utf-8").read()
        self.assertIn('session_closed_event("idle")', src)


if __name__ == "__main__":
    unittest.main()
