"""In-process metrics — rolling p50/p95 (last 200 samples) + counters."""
import math
import threading
from collections import Counter, deque

WINDOW = 200

STAT_NAMES = (
    "first_partial_ms",
    "first_partial_from_audio_ms",
    "post_speech_final_ms",
    "audio_to_final_ms",
    "queue_wait_ms",
    "chunk_compute_ms",
    "finalize_ms",
    "compute_rtf",
)


class Rolling:
    def __init__(self, window=WINDOW):
        self._d = deque(maxlen=window)

    def add(self, value):
        self._d.append(float(value))

    def __len__(self):
        return len(self._d)

    def percentile(self, q):
        if not self._d:
            return None
        ordered = sorted(self._d)
        idx = max(0, min(len(ordered) - 1, int(math.ceil(q / 100.0 * len(ordered))) - 1))
        return round(ordered[idx], 3)

    def snapshot(self):
        return {"p50": self.percentile(50), "p95": self.percentile(95), "n": len(self._d)}


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.stats = {name: Rolling() for name in STAT_NAMES}
        self.counters = Counter()
        self.error_codes = Counter()

    def observe(self, name, value):
        with self._lock:
            if name not in self.stats:
                raise KeyError(name)
            self.stats[name].add(value)

    def inc(self, name, amount=1):
        with self._lock:
            self.counters[name] += amount

    def error(self, code):
        with self._lock:
            self.error_codes[code] += 1

    def snapshot(self):
        with self._lock:
            return {
                **{name: self.stats[name].snapshot() for name in STAT_NAMES},
                "counters": dict(self.counters),
                "errors_by_code": dict(self.error_codes),
            }
