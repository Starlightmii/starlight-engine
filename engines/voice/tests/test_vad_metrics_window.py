"""Window-scope tests for VADTelemetry rates (2026-10-18 fix).

History: false_alarm_proxy_rate and transitions_per_min divided
CUMULATIVE counters by the WINDOW's sample count, so after hours of
uptime a small window read as "491 transitions/min, 90% false alarms"
while the live gate was healthy. Both sides must live in the window.

Run:  pytest engines/voice/tests/test_vad_metrics_window.py -v
"""
import os
import sys

_VOICE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.abspath(_VOICE_DIR))

from vad_metrics import VADTelemetry, VADSample  # noqa: E402


class FakeGate:
    """Hours-old cumulative counters — the trap these tests guard."""

    def __init__(self):
        self.speech_on_events = 50_000
        self.speech_off_events = 50_000
        self.mean_frame_ms = 0.0


def _sample(i, is_speech, rms=0.005, wake_score=None):
    return VADSample(
        ts=1000.0 + i * 0.08,  # 80ms chunk cadence
        prob=0.9 if is_speech else 0.01,
        is_speech=is_speech,
        chunk_len=1280,
        rms=rms,
        wake_score=wake_score,
    )


def _tel_with(samples, **totals):
    tel = VADTelemetry(gate=FakeGate(), wake_detector=None)
    tel._samples.extend(samples)
    tel.total_chunks = len(samples)
    for k, v in totals.items():
        setattr(tel, k, v)
    return tel


class TestWindowScopedRates:
    def test_transitions_not_inflated_by_cumulative_counters(self):
        tel = _tel_with([_sample(i, False) for i in range(100)])
        s = tel.summary()
        assert s["transitions_per_min"] == 0.0
        assert s["speech_on_events"] == 0
        assert s["speech_off_events"] == 0
        assert s["speech_on_events_total"] == 50_000

    def test_transitions_counted_inside_window(self):
        pattern = [i % 2 == 1 for i in range(10)]  # 9 transitions
        tel = _tel_with([_sample(i, sp) for i, sp in enumerate(pattern)])
        s = tel.summary()
        assert s["transitions_window"] == 9
        assert s["transitions_per_min"] == 750.0  # 9 / (0.72s / 60)

    def test_false_alarm_rate_is_window_scoped(self):
        samples = (
            [_sample(i, False, rms=0.005) for i in range(100)]      # silence
            + [_sample(100 + i, True, rms=0.005) for i in range(10)]  # FA
            + [_sample(110 + i, True, rms=0.05) for i in range(50)]   # speech
        )
        tel = _tel_with(samples, total_false_alarm_proxy=9999)
        s = tel.summary()
        assert s["false_alarm_proxy_rate"] == round(10 / 110, 4)
        assert s["total_false_alarms"] == 9999  # cumulative key intact

    def test_false_alarm_rate_zero_without_low_rms_frames(self):
        tel = _tel_with([_sample(i, True, rms=0.05) for i in range(20)])
        assert tel.summary()["false_alarm_proxy_rate"] == 0.0

    def test_miss_rate_is_window_scoped(self):
        samples = (
            [_sample(i, False, rms=0.005, wake_score=0.9) for i in range(4)]
            + [_sample(4 + i, True, rms=0.05, wake_score=0.9)
               for i in range(6)]
        )
        tel = _tel_with(samples, total_miss_proxy=777)
        assert tel.summary()["miss_proxy_rate"] == round(4 / 10, 4)

    def test_no_data_status_preserved(self):
        tel = VADTelemetry(gate=FakeGate(), wake_detector=None)
        assert tel.summary()["status"] == "no_data"
