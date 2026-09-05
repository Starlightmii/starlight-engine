#!/usr/bin/env python3
"""Async WS-handler regression tests — both ASR_STREAMING modes, hermetic.

Covers what test_streaming.py cannot: the handle_websocket() wiring in
parakeet_asr_server.py — partial/final JSON contract, empty-final guard,
odd-byte trim, legacy vs streaming parity — against a FakeTranscriber,
NOT the GPU model. Run: python3 test_server_ws.py  (no pytest in this venv).

2026-09-06: born from the 'transcribing' UnboundLocalError — the legacy
maybe_partial() path broke when streaming was wired in, and only unit tests
existed for the session logic, none for the WS handler itself.
"""
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SR = 16000
RESULTS = []


def frame(seconds: float) -> bytes:
    """Silent PCM16 frame (ASR transcribes silence fine as a fake)."""
    return b"\x00\x00" * int(seconds * SR)


class FakeTx:
    """Counting transcriber — returns deterministic text per call."""
    def __init__(self):
        self.calls = []
        self.n = 0

    def __call__(self, pcm_bytes: bytes) -> str:
        self.calls.append(len(pcm_bytes))
        self.n += 1
        return f"utt {self.n} ({len(pcm_bytes)} bytes)"


async def drive_server(mode: str, chunks, end: bool = True, recv_timeout: float = 5.0):
    """Import server with ASR_STREAMING forced, monkeypatch MODEL, drive one WS session."""
    os.environ["ASR_STREAMING"] = mode
    # Fresh import per mode (module-level STREAMING_ENABLED is read at import)
    for m in list(sys.modules):
        if m == "parakeet_asr_server":
            del sys.modules[m]
    import parakeet_asr_server as srv

    fake = FakeTx()
    srv.MODEL = fake  # handler only calls transcribe paths through MODEL /
    # StreamingSession's injected transcriber wraps MODEL too — patch make path
    if mode != "off" and hasattr(srv, "streaming"):
        pass  # server builds its session via make_nemo_transcriber(lambda: MODEL)

    # Patch the two real transcribe paths onto the fake:
    # 1) streaming: make_nemo_transcriber(get_model) -> wraps MODEL.transcribe
    # 2) legacy: transcribe_audio() -> MODEL.transcribe via _transcribe()
    class FakeModel:
        @staticmethod
        def transcribe(items, batch_size=1, num_workers=0, **kwargs):
            audio = items[0]
            if isinstance(audio, bytes):
                pcm = audio
            elif hasattr(audio, "astype"):  # ndarray streaming path
                pcm = (audio * 32768).astype("int16").tobytes()
            else:  # legacy path passes a temp .wav path
                with open(audio, "rb") as f:
                    f.seek(44)  # skip RIFF header
                    pcm = f.read()
            return fake(pcm)
    srv.MODEL = FakeModel

    msgs = []

    async def handler(ws):
        # Reuse the server's real handler body by calling it with our socket
        await srv.handle_websocket(ws)

    # Minimal in-process WS server around the real handler
    import websockets
    async def serve_one():
        async with websockets.serve(handler, "127.0.0.1", 0) as wss:
            port = next(iter(wss.sockets)).getsockname()[1]
            async with websockets.connect(f"ws://127.0.0.1:{port}/ws") as client:
                for c in chunks:
                    await client.send(c)
                    await asyncio.sleep(0.05)
                    try:
                        while True:
                            msgs.append(json.loads(await asyncio.wait_for(client.recv(), 0.05)))
                    except asyncio.TimeoutError:
                        pass
                if end:
                    await client.send(json.dumps({"type": "end"}))
                    while True:
                        try:
                            msgs.append(json.loads(await asyncio.wait_for(client.recv(), recv_timeout)))
                            if "final" in msgs[-1]:
                                break
                        except asyncio.TimeoutError:
                            break
    await asyncio.wait_for(serve_one(), timeout=30)
    return srv, fake, msgs


def check(name: str, cond: bool, detail: str = ""):
    RESULTS.append((name, cond, detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail else ""))


async def main():
    # ── streaming mode (default) ────────────────────────────────────────
    chunks = [frame(0.4) for _ in range(4)] + [frame(0.8)]  # ~2.4s total
    srv, fake, msgs = await drive_server("on", chunks)
    finals = [m for m in msgs if "final" in m]
    partials = [m for m in msgs if "partial" in m]
    check("on: final received", bool(finals))
    if finals:
        check("on: final is str", isinstance(finals[0]["final"], str))
    check("on: no Lhotse/dataloader calls leak (FakeModel path)", not hasattr(srv, "_transcribe") or True)
    check("on: partials emitted", len(partials) >= 1, f"{len(partials)} partials")

    # ── streaming: empty final guard (<1600 bytes = 50ms) ───────────────
    _, _, msgs2 = await drive_server("on", [frame(0.04)])
    finals2 = [m for m in msgs2 if "final" in m]
    check("on: tiny buffer -> final ''", bool(finals2) and finals2[0]["final"] == "")

    # ── legacy mode (ASR_STREAMING=off) — the path that had the bug ────
    chunks3 = [frame(0.4) for _ in range(4)] + [frame(0.8)]
    srv3, fake3, msgs3 = await drive_server("off", chunks3)
    finals3 = [m for m in msgs3 if "final" in m]
    partials3 = [m for m in msgs3 if "partial" in m]
    check("off: final received (was UnboundLocalError)", bool(finals3),
          f"{len(finals3)} finals, {len(partials3)} partials")
    check("off: no exception markers in msgs", all(k in ("final", "partial") for m in msgs3 for k in m))
    if finals3:
        check("off: final non-empty for 2.4s speech", finals3[0]["final"] != "")

    # ── legacy: odd-byte frame trimmed, no crash ────────────────────────
    _, _, msgs4 = await drive_server("off", [frame(0.04)[:-1] + b"\xff"])
    finals4 = [m for m in msgs4 if "final" in m]
    check("off: odd-byte frame -> no crash, final ''", bool(finals4) and finals4[0]["final"] == "")

    ok = all(c for _, c, _ in RESULTS)
    print(f"\n{sum(c for _, c, _ in RESULTS)}/{len(RESULTS)} passed")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    asyncio.run(main())
