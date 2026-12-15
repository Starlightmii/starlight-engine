"""Mic lease races exercise the real control and watchdog functions without hardware."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from mic_lease import MicLease


@pytest.fixture
def service(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("_mic_lease_race_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    state = SimpleNamespace(module=module, now=1000.0, before_lock=None,
                            after_lock=None, target=None, stops=0)

    class InterleavingLock:
        """Run another completed request at a deterministic scheduling boundary."""
        held = False

        def __enter__(self):
            action, state.before_lock = state.before_lock, None
            if action is not None:
                action()
            assert not self.held
            self.held = True
            return self

        def __exit__(self, *args):
            self.held = False
            action, state.after_lock = state.after_lock, None
            if action is not None:
                action()

    lock = InterleavingLock()
    state.lock = lock
    config = {"mic_muted": False, "mic_muted_owner": None,
              "mic_muted_by": None, "mic_muted_at": 0.0}
    monkeypatch.setattr(module, "CONFIG", config)
    monkeypatch.setattr(module, "MIC_LEASE", MicLease(
        ttl_s=module.MIC_MUTE_LEASE_S, clock=lambda: state.now))
    monkeypatch.setattr(module, "_MIC_GRANTS", {})
    monkeypatch.setattr(module, "_MIC_LOCK", lock)
    monkeypatch.setattr(module, "_MIC_WATCHDOG_STARTED", False)

    class Worker:
        def __init__(self, *, target, **kwargs):
            state.target = target

        def start(self):
            pass

    monkeypatch.setattr(module, "threading", SimpleNamespace(Thread=Worker))
    clock = SimpleNamespace(time=lambda: state.now, sleep=lambda _: None)
    monkeypatch.setattr(module, "time", clock)

    def stop():
        assert not lock.held, "ASR transport I/O must stay outside the mic state lock"
        state.stops += 1
        stream.active = False
        return True

    stream = SimpleNamespace(active=False, stop=stop)
    state.stream = stream
    monkeypatch.setattr(module, "_PIPELINE", SimpleNamespace(live_asr=stream))
    state.post = lambda muted, owner: module._apply_mic_config(
        {"mic_muted": muted, "owner": owner})

    class EndTick(BaseException):
        pass

    def tick():
        count = 0

        def sleep(_):
            nonlocal count
            count += 1
            if count > 1:
                raise EndTick()

        clock.sleep = sleep
        module._mic_lease_watchdog()
        with pytest.raises(EndTick):
            state.target()

    state.tick = tick
    return state


@pytest.mark.parametrize("renewed_owner", ["panel", "new-panel"])
def test_watchdog_cannot_erase_renewal_before_lock(service, renewed_owner):
    m = service.module
    service.post(True, "panel")
    service.now += m.MIC_MUTE_LEASE_S + 1
    acknowledgements = []
    service.before_lock = lambda: acknowledgements.append(
        service.post(True, renewed_owner))

    service.tick()

    assert acknowledgements[0]["mic_muted"] is True
    assert m.MIC_LEASE.owner() == renewed_owner
    assert m.CONFIG["mic_muted"] is True
    assert m.CONFIG["mic_muted_owner"] == renewed_owner
    assert m._MIC_GRANTS[renewed_owner].token == m.MIC_LEASE.token


@pytest.mark.parametrize("replacement_muted", [True, False])
def test_cached_state_cannot_overwrite_a_newer_request(service, monkeypatch, replacement_muted):
    m = service.module
    service.post(True, "panel")
    actual_owner = m.MIC_LEASE.owner
    newer = [lambda: service.post(replacement_muted,
                                  "new-panel" if replacement_muted else "panel")]

    def observed_owner():
        observed = actual_owner()
        if newer:
            action = newer.pop()
            if service.lock.held:
                # A concurrent request waits until the atomic mutation finishes.
                service.after_lock = action
            else:
                # The old handler yielded after reading a now-stale snapshot.
                action()
        return observed

    monkeypatch.setattr(m.MIC_LEASE, "owner", observed_owner)
    service.post(True, "panel")

    expected = "new-panel" if replacement_muted else None
    assert actual_owner() == expected
    assert m.CONFIG["mic_muted"] is replacement_muted
    assert m.CONFIG["mic_muted_owner"] == expected
    assert m.CONFIG["mic_muted_by"] == expected
    if replacement_muted:
        assert m._MIC_GRANTS[expected].token == m.MIC_LEASE.token
    else:
        assert m.CONFIG["mic_muted_at"] == 0.0


def test_live_lease_is_preserved_then_expired_lease_is_released(service):
    m = service.module
    service.post(True, "panel")
    service.tick()
    assert m.CONFIG["mic_muted"] is True
    service.now += m.MIC_MUTE_LEASE_S + 1
    service.tick()
    assert m.MIC_LEASE.owner() is None
    assert m.CONFIG == {"mic_muted": False, "mic_muted_owner": None,
                        "mic_muted_by": None, "mic_muted_at": 0.0}
    assert m._MIC_GRANTS == {}


def test_stale_release_preserves_the_current_holder(service):
    m = service.module
    service.post(True, "old-panel")
    service.post(True, "new-panel")
    acknowledgement = service.post(False, "old-panel")
    assert acknowledgement == {"mic_muted": True, "mic_muted_owner": "new-panel"}
    assert m.MIC_LEASE.owner() == "new-panel"
    assert m.CONFIG["mic_muted_owner"] == "new-panel"


def test_asr_release_stays_outside_mic_state_lock(service):
    service.stream.active = True
    service.post(True, "panel")
    assert service.stops == 1
    assert not service.stream.active
