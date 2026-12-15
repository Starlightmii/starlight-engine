"""Step F: what "turn latency" means here, and how each stage is timed.

DEFINITION (end of user speech -> first TTS audio sample):

    t0   endpoint confirmed by the voice loop (VAD silence, or explicit
         end-of-utterance)  -- NOT the moment the user stops moving their
         mouth, which we cannot observe without a physical endpoint signal
    t1   ASR final transcript received
    t2   LLM first token received
    t3   first TTS audio sample handed to the output device

    turn_latency = t3 - t0        (the number a human actually waits)
    stage_ms.asr_ms     = t1 - t0
    stage_ms.llm_ttft_ms= t2 - t1
    stage_ms.tts_ms     = t3 - t2   (queue wait + synth + first chunk)

Why not "last audio sample sent to the ASR socket": with a 10 s
no-audio-commit endpoint (docs/asr-endpoint-2026-10-17.md) that would hide
the dominant cost behind a timer.

Limits, stated up front:
  * t0 is a server-side inference (silence threshold), so it lags the true
    end of speech by roughly the VAD hangover.
  * t3 is the first sample *queued*, not the first sample audible - output
    device latency is not included and is not measurable from here.
"""
import json
import time


class TurnTimer:
    """Accumulates the stage timestamps for one turn."""

    __slots__ = ("t0", "t1", "t2", "t3", "extra")

    def __init__(self):
        self.t0 = None      # endpoint confirmed
        self.t1 = None      # ASR final
        self.t2 = None      # LLM first token
        self.t3 = None      # first TTS audio queued
        self.extra = {}

    def endpoint(self):
        if self.t0 is None:
            self.t0 = time.monotonic()

    def asr_final(self):
        if self.t0 is None:
            self.endpoint()
        if self.t1 is None:
            self.t1 = time.monotonic()

    def llm_first_token(self):
        if self.t1 is None:
            self.asr_final()
        if self.t2 is None:
            self.t2 = time.monotonic()

    def tts_first_audio(self):
        if self.t2 is None:
            self.llm_first_token()
        if self.t3 is None:
            self.t3 = time.monotonic()

    def mark(self, name):
        self.extra[name] = time.monotonic()

    # ── derived ────────────────────────────────────────────────────────────
    @property
    def turn_ms(self):
        """t3 - t0, or None if the turn never reached audio."""
        if self.t0 is None or self.t3 is None:
            return None
        return (self.t3 - self.t0) * 1000.0

    def stage_ms(self):
        out = {}
        if self.t0 is not None and self.t1 is not None:
            out["asr_ms"] = round((self.t1 - self.t0) * 1000, 1)
        if self.t1 is not None and self.t2 is not None:
            out["llm_ttft_ms"] = round((self.t2 - self.t1) * 1000, 1)
        if self.t2 is not None and self.t3 is not None:
            out["tts_ms"] = round((self.t3 - self.t2) * 1000, 1)
        out.update({k: round((v - self.t0) * 1000, 1)
                    for k, v in self.extra.items()})
        return out

    def to_dict(self):
        return {"turn_ms": (round(self.turn_ms, 1)
                            if self.turn_ms is not None else None),
                "stage_ms": self.stage_ms(),
                "marks": sorted(self.extra)}

    def __repr__(self):
        return f"<TurnTimer turn={self.turn_ms} {self.stage_ms()}>"


def summarise(turn_ms_list):
    """p50/p95 over a list of turn latencies (ms)."""
    vals = sorted(v for v in turn_ms_list if v is not None)
    if not vals:
        return {"n": 0}
    import statistics
    p95 = vals[max(0, int(len(vals) * 0.95) - 1)]
    return {"n": len(vals),
            "p50_ms": round(statistics.median(vals), 1),
            "p95_ms": round(p95, 1),
            "max_ms": round(vals[-1], 1),
            "min_ms": round(vals[0], 1)}