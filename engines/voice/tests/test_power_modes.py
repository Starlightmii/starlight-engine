"""Process, health and control protocol fixtures. No real service changes."""
import subprocess
import threading
import time

import pytest

import power_modes as P
import runtime_control as runtime
import voice_controls
import wake_lock


class FakeHost:
    def __init__(self, modern=False):
        self.running = P.MODES["boost"].copy()
        self.broken = set()
        self.refuse = set()
        self.actions = []
        self.warm_calls = 0
        self.warm_ok = True
        self.legacy = not modern
        self.hold = None
        self.gpu_available = True
        self.lingering = {}
        self.pid = dict(stt=100, tts=101, llm=102)
        self.usage = dict(stt=1388, tts=1118, llm=2886)

    def units(self):
        return P.UNITS.copy() if self.legacy else dict(P.UNITS, stt="starlight-asr.service")

    def key(self, unit):
        return next(k for k, name in self.units().items() if name == unit)

    def inspect(self, unit):
        k = self.key(unit)
        pid = self.pid[k] if self.running[k] else 0
        return {"state": "active" if pid else "inactive", "pid": pid,
                "pids": [pid] if pid else [], "result": "success"}

    def change(self, unit, enabled):
        key = self.key(unit)
        self.actions.append(("start" if enabled else "stop", unit))
        if self.hold:
            self.hold.wait(2)
        if key in self.refuse:
            raise OSError()
        self.running[key] = enabled
        if enabled:
            self.pid[key] += 10

    def gpu(self):
        if self.gpu_available:
            usage = {self.pid[k]: self.usage[k] for k in self.pid if self.running[k]}
            usage.update(self.lingering)
            return sum(usage.values()) + 37, usage
        return None

    def healthy(self, key, unit):
        return self.running[key] and key not in self.broken

    def warm(self):
        self.warm_calls += 1
        return self.warm_ok


@pytest.fixture
def stack(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    host = FakeHost()
    p = P.PowerManager(host=host, timeout=0)
    monkeypatch.setattr(P, "_DEFAULT", p)
    monkeypatch.setattr(wake_lock, "_DEFAULT", None)
    return p, host


def test_stop_reaps_only_model_units_and_verifies_gpu(stack):
    p, host = stack
    result = p.set_mode("power_save")
    assert result["ok"] and result["mode"] == "power_save"
    assert host.actions == [("stop", name) for name in P.UNITS.values()]
    assert result["before_mib"] == 5429 and result["after_mib"] == 37
    assert result["freed_mib"] == 5392 and result["starlight_after_mib"] == 0
    assert p.path.stat().st_mode & 0o777 == 0o600
    assert not P.allow_start("stt")
    assert P.PowerManager(p.path, host=host).status()["mode"] == "power_save"
    assert p.set_mode("power_save")["ok"] and len(host.actions) == 3
    assert p.set_mode("boost")["ok"]
    assert host.actions[3:] == [("start", name) for name in P.UNITS.values()]
    assert host.warm_calls == 1 and p.status()["warmed"]
    assert P.allow_start("stt")
    assert "starlight-voice-loop" not in str(host.actions)


@pytest.mark.parametrize("operation", ["balanced", "stt_off", "toggle"])
def test_balanced_exact_target(stack, operation):
    p, host = stack
    result = p.set_component("stt", False) if operation == "toggle" else p.set_mode(operation)
    assert result["ok"] and result["mode"] == "balanced"
    assert host.actions == [("stop", "parakeet-asr.service")]
    assert result["freed_mib"] == 1388
    assert p.set_component("stt", True)["mode"] == "boost"
    assert host.actions[-1] == ("start", "parakeet-asr.service")


def test_authoritative_new_unit_and_no_remote_ownership(monkeypatch):
    import asr_watchdog
    host = P.LocalHost()
    monkeypatch.setattr(asr_watchdog, "asr_target", lambda: ("http://127.0.0.1:8780/health/ready", "starlight-asr.service"))
    assert host.units()["stt"] == "starlight-asr.service"
    monkeypatch.setattr(asr_watchdog, "asr_target", lambda: ("http://remote", None))
    with pytest.raises(ValueError):
        host.units()
    with pytest.raises(ValueError):
        host.change("starlight-voice-loop.service", False)


def test_systemd_and_smi_transport(monkeypatch):
    calls = []
    def run(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs["timeout"] > 0 and not kwargs.get("shell")
        text = ("LoadState=loaded\nActiveState=active\nMainPID=300\nResult=success\n"
                if "show" in cmd else "5415\n" if "--query-gpu=memory.used" in cmd else
                "300, 1388\n 120, 2886\n301, 1118\n")
        return subprocess.CompletedProcess(cmd, 0, text, "")
    monkeypatch.setattr(P.subprocess, "run", run)
    host = P.LocalHost()
    host.change(P.UNITS["stt"], False)
    host.change(P.UNITS["llm"], True)
    assert calls[:2] == [["systemctl", "--user", "stop", "parakeet-asr.service"],
                         ["systemctl", "--user", "start", "starlight-llm.service", "--no-block"]]
    assert host.inspect(P.UNITS["stt"])["pid"] == 300
    assert host.gpu() == (5415, {300: 1388, 120: 2886, 301: 1118})


def test_one_token_warm_and_ready_check(monkeypatch):
    seen = []
    def http(port, path, body=None, timeout=1.0):
        seen.append((port, path, body))
        if path == "/props":
            return {"model_alias":"spark-x2.6-4b"}
        if path == "/health":
            return {"ready":False,"degraded":True,"status":"idle"}
        return {"choices":[{"message":{}}], "usage":{"completion_tokens":1}}
    monkeypatch.setattr(P, "_http", http)
    h = P.LocalHost()
    assert h.warm()
    port, path, body = seen[-1]
    assert port == 8081 and path == "/v1/chat/completions"
    assert body["max_tokens"] == 1 and body["model"] == "spark-x2.6-4b"
    assert not h.healthy("tts", P.UNITS["tts"])


@pytest.mark.parametrize("fault", ["failed start", "unready", "warm", "gpu"])
def test_no_fake_boost(stack, fault):
    p, host = stack
    assert p.set_mode("power_save")["ok"]
    if fault == "failed start":
        host.refuse.add("stt")
    elif fault == "unready":
        host.broken.add("tts")
    elif fault == "warm":
        host.warm_ok = False
    else:
        host.gpu_available = False
    result = p.set_mode("boost")
    assert not result["ok"] and result["mode"] == "partial" and result["errors"]
    assert result["requested_mode"] == "boost"
    if fault == "gpu":
        assert result["after_mib"] is None and result["freed_mib"] is None
    assert p.status()["mode"] == "partial"
    if fault == "warm":
        host.warm_ok = True
        assert p.set_mode("boost")["warmed"]
        assert p.status()["ok"]


@pytest.mark.parametrize("fault", ["lingering", "refused"])
def test_no_fake_zero(stack, fault):
    p, host = stack
    if fault == "lingering":
        host.lingering[host.pid["llm"]] = 512
    else:
        host.refuse.add("llm")
    result = p.set_mode("power_save")
    assert not result["ok"] and result["mode"] == "partial"
    assert result["starlight_after_mib"] > 0
    assert p.status()["mode"] == "partial"
    if fault == "lingering":
        host.lingering.clear()
        assert p.status()["mode"] == "power_save"


def test_custom_and_concurrent_change(stack):
    p, host = stack
    host.hold = threading.Event()
    worker = threading.Thread(target=p.set_component, args=("tts", False))
    worker.start()
    try:
        for _ in range(100):
            if host.actions:
                break
            time.sleep(.005)
        assert p.transitioning and not p.set_mode("power_save")["ok"]
    finally:
        host.hold.set()
        worker.join(2)
    assert p.mode == "custom"
    assert p.desired == dict(stt=True, llm=True, tts=False)
    assert len(host.actions) == 1
    assert p.set_component("tts", True)["mode"] == "boost"


def test_intent_failure_no_service_effect(stack, monkeypatch):
    p, host = stack
    def fail(*args):
        raise OSError()
    monkeypatch.setattr(P.control_state, "save", fail)
    assert not p.set_mode("power_save")["ok"]
    assert not host.actions and p.mode == "boost" and not p.transitioning


def test_corrupt_state_disables_automatic_start(stack):
    p, host = stack
    p.path.parent.mkdir(exist_ok=True)
    p.path.write_text('{"bad":true}')
    other = P.PowerManager(path=p.path, host=host, timeout=0)
    assert other.state_error and not P.allow_start("stt")
    assert not other.status()["ok"] and not other.set_component("stt", True)["ok"]
    assert not host.actions


def test_intent_blocks_recovery(stack, monkeypatch):
    import asr_watchdog
    import system_monitor
    p, _ = stack
    p.set_mode("power_save")
    monkeypatch.setattr(asr_watchdog, "asr_target", lambda: ("local", "starlight-asr.service"))
    monkeypatch.setattr(system_monitor, "active_asr_unit", lambda: "starlight-asr")
    monkeypatch.setattr(system_monitor, "active_tts_unit", lambda: "starlight-ggml-tts")
    monkeypatch.setattr(P.subprocess, "run", lambda *a,**k: pytest.fail("must stay stopped"))
    assert not asr_watchdog.restart_asr_service()
    assert not system_monitor.try_heal_service("starlight-ggml-tts")
    assert not system_monitor.try_heal_service("starlight-asr")


def test_api_fresh_nonce_and_no_replay(monkeypatch):
    calls = []
    def request(opener, req, timeout, *, write):
        calls.append((req.full_url,req.headers,write))
        if not write:
            return {"control_token":f"nonce{len(calls)}"}
        return {"ok": True, "changed": True}
    monkeypatch.setattr(runtime, "_request", request)
    runtime.post_power("/power/mode", {"mode":"boost"})
    runtime.post_power("/power/unlock", {})
    assert len(calls) == 4
    assert calls[1][1]["X-starlight-control"] == "nonce1"
    assert calls[-1][1]["X-starlight-control"] == "nonce3"
    with pytest.raises(runtime.ControlError):
        runtime.post_power("/chat", {})
    assert len(calls) == 4


def test_offline_and_owner_cloud_preference(monkeypatch, stack):
    from brain import provider
    import realtime_voice
    p, _ = stack
    p.set_mode("power_save")
    seen = []
    class Gateway:
        model = "configured"
        base = "http://127.0.0.1:20128/v1"
        def request(self, messages, tools, **kwargs):
            assert not tools and len(messages) == 2
            seen.append(messages[-1]["content"])
            return {"finish_reason":"stop","message":{"content":"ready"}}
    monkeypatch.setattr(provider, "configured", lambda mode: Gateway())
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")
    assert voice_controls.text_reply("simple", "moonlight")[1] is None
    assert not seen
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "both")
    assert voice_controls.text_reply("simple", "moonlight") == ("ready", "configured")
    assert seen == ["simple"]
    Gateway.base = "https://example.invalid/v1"
    assert voice_controls.text_reply("simple", "moonlight")[1] is None
    assert len(seen) == 1


def test_bad_stop_result_is_not_clean(stack, monkeypatch):
    p, host = stack
    inspect = host.inspect
    def result(unit):
        row = inspect(unit)
        if not row["pid"] and unit == P.UNITS["stt"]:
            row["result"] = "timeout"
        return row
    monkeypatch.setattr(host, "inspect", result)
    reply = p.set_mode("balanced")
    assert not reply["ok"] and reply["mode"] == "partial"
    assert not p.status()["ok"]


def test_lagging_driver_recovers_and_reports_component_totals(stack, monkeypatch):
    p, host = stack
    p.timeout = .5
    sample = host.gpu
    def lag():
        if not host.running["stt"] and not host.lingering:
            host.lingering[host.pid["stt"]] = 1
            used, rows = sample()
            host.lingering.clear()
            monkeypatch.setattr(host, "gpu", sample)
            return used, rows
        return sample()
    monkeypatch.setattr(host, "gpu", lag)
    reply = p.set_mode("balanced")
    assert reply["ok"] and reply["freed_mib"] == host.usage["stt"]
    assert reply["components"]["stt"]["gpu_mib"] == 0
    assert reply["components"]["tts"]["gpu_mib"] == host.usage["tts"]


def test_warm_needs_a_generation_receipt(monkeypatch):
    monkeypatch.setattr(P, "_http", lambda *a, **k: {"choices": [{}]})
    assert not P.LocalHost().warm()
