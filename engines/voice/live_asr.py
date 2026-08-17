"""Live ASR streaming — ChatGPT/Gemini-style real-time transcription.

Instead of buffering the whole command and re-transcribing it AFTER silence
(~0.4s of dead time), this streams each mic chunk to the ASR WebSocket AS IT
ARRIVES. The server computes partials in parallel with the user's speech, so
when silence is detected the final transcript is ready near-instantly (the
server reuses the last partial's en-US hypothesis and only adds one hi-IN
pass).

Usage (from the pipeline audio loop):
    stream = LiveASRStream(on_partial=cb)
    stream.start()                 # when recording starts (wake / barge-in)
    stream.send_chunk(chunk)       # every mic chunk while recording
    text = stream.finish(timeout)  # on silence → returns final transcript
"""

import asyncio
import json
import logging
import queue
import threading
import time

import numpy as np

logger = logging.getLogger("moonlight.live_asr")

ASR_WS_URL = "ws://127.0.0.1:8765/ws"

# Sentinel objects for the send queue
_STOP = object()     # close the connection
_END = object()      # send {"type":"end"} and await final


class LiveASRStream:
    """Stream mic audio to the ASR server live; return the final transcript."""

    def __init__(self, on_partial=None):
        self.on_partial = on_partial          # callback(partial_text)
        self._send_q: "queue.Queue" = queue.Queue()
        self._thread = None
        self._loop = None
        self.active = False
        self.last_partial = ""
        self._final = None
        self._final_ready = threading.Event()
        self._connected = threading.Event()
        self._connect_failed = threading.Event()

    # ── public API ────────────────────────────────────────────────
    def start(self):
        """Open the ASR WebSocket in a background thread."""
        if self.active:
            return
        self.active = True
        self._final = None
        self._final_ready.clear()
        self._connected.clear()
        self._connect_failed.clear()
        self.last_partial = ""
        # Drain any stale items
        while not self._send_q.empty():
            try:
                self._send_q.get_nowait()
            except queue.Empty:
                break
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        # Wait briefly for the connection so early chunks aren't dropped
        self._connected.wait(timeout=3.0)

    def send_chunk(self, chunk: np.ndarray):
        """Queue one audio chunk (int16 @16kHz) for streaming."""
        if not self.active:
            return
        try:
            self._send_q.put_nowait(chunk.astype(np.int16).tobytes())
        except Exception:
            pass

    def finish(self, timeout: float = 8.0) -> str:
        """Signal end-of-speech and block until the final transcript arrives."""
        if not self.active:
            return ""
        try:
            self._send_q.put_nowait(_END)
        except Exception:
            pass
        got = self._final_ready.wait(timeout=timeout)
        self.active = False
        # Ask the worker to close
        try:
            self._send_q.put_nowait(_STOP)
        except Exception:
            pass
        if got and self._final is not None:
            return self._final
        # Fall back to the best partial we saw
        return self.last_partial

    def cancel(self):
        """Abort without waiting for a final."""
        self.active = False
        try:
            self._send_q.put_nowait(_STOP)
        except Exception:
            pass

    # ── background worker ─────────────────────────────────────────
    def _run(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._stream())
        except Exception as e:
            logger.warning(f"[LIVE_ASR] worker error: {e}")
            self._connect_failed.set()
            self._final_ready.set()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    async def _stream(self):
        import websockets
        try:
            async with websockets.connect(
                ASR_WS_URL, max_size=10_000_000, open_timeout=5
            ) as ws:
                self._connected.set()
                recv_task = asyncio.create_task(self._recv_loop(ws))
                try:
                    while True:
                        item = await asyncio.get_event_loop().run_in_executor(
                            None, self._send_q.get
                        )
                        if item is _STOP:
                            break
                        if item is _END:
                            await ws.send(json.dumps({"type": "end"}))
                            # Keep draining recv until final arrives
                            continue
                        await ws.send(item)
                finally:
                    recv_task.cancel()
        except Exception as e:
            logger.warning(f"[LIVE_ASR] connection failed: {e}")
            self._connect_failed.set()
            self._final_ready.set()

    async def _recv_loop(self, ws):
        try:
            while True:
                msg = await ws.recv()
                try:
                    d = json.loads(msg)
                except Exception:
                    continue
                if "partial" in d and d["partial"]:
                    self.last_partial = d["partial"]
                    if self.on_partial:
                        try:
                            self.on_partial(d["partial"])
                        except Exception:
                            pass
                elif "final" in d:
                    self._final = d.get("final", "")
                    self._final_ready.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
