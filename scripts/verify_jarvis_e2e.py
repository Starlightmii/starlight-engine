#!/usr/bin/env python3
"""Phase 5 J.A.R.V.I.S. end-to-end verifier (offline + optional live read-only).

Default mode is fully offline and isolated: routing/schema audit matrix,
security red-team checks, Autopilot, CLI dispatch, Canvas handoff wiring
and packaged-artifact checks run against a temporary XDG/state tree and
never touch live services, the microphone, or credentials.

    scripts/verify_jarvis_e2e.py                    # offline checks
    scripts/verify_jarvis_e2e.py --live-readonly    # + read-only live probes
    scripts/verify_jarvis_e2e.py --pytest           # + Phase 5 pytest suite
    scripts/verify_jarvis_e2e.py --all              # everything

Live mode only issues GETs to loopback http://127.0.0.1:8760 and read-only
host queries (systemctl is-active, nvidia-smi, pacman -Q). It never POSTs,
restarts services, or mutates state. Exit status is nonzero on any failure.
"""
from __future__ import annotations

import os
import sys

# The voice stack needs the project venv (system python3 lacks yaml etc.).
# Re-exec once under the known venv when needed so the file stays directly
# executable as scripts/verify_jarvis_e2e.py.
try:
    import yaml  # noqa: F401
except ImportError:
    _venv = "/opt/starlight-venvs/moonlight-v2/bin/python3"
    if os.path.exists(_venv) and not os.environ.get("STARLIGHT_E2E_REEXEC"):
        os.environ["STARLIGHT_E2E_REEXEC"] = "1"
        os.execv(_venv, [_venv, os.path.abspath(__file__), *sys.argv[1:]])

import ast
import json
import subprocess
import tempfile
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VOICE = ROOT / "engines" / "voice"
for _p in (str(ROOT), str(VOICE), str(ROOT / "engines" / "tts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Isolated runtime state BEFORE importing voice modules.
_REAL_RUNTIME_DIR = os.environ.get("XDG_RUNTIME_DIR", "")
_TMP = Path(tempfile.mkdtemp(prefix="starlight-e2e-"))
for _name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    _folder = _TMP / _name.lower()
    _folder.mkdir(parents=True, exist_ok=True)
    os.environ[_name] = str(_folder)
os.environ.update({
    "STARLIGHT_AGENT_MODE": "universal",
    "STARLIGHT_CANVAS_NO_SPAWN": "1",
    "STARLIGHT_CANVAS_REPORTS_DIR": str(_TMP / "reports"),
    "STARLIGHT_CANVAS_ALLOWED_ROOTS": str(_TMP),
    "STARLIGHT_NOTIFICATIONS_PATH": str(_TMP / "notifications.jsonl"),
    "STARLIGHT_ALARMS_DB": str(_TMP / "alarms.db"),
    "STARLIGHT_EXPERIENCE_LEDGER": str(_TMP / "experiences.jsonl"),
    "STARLIGHT_BROWSER_GUARD": str(_TMP / "browser_guard.json"),
    "STARLIGHT_KWS_DIR": str(_TMP / "missing-kws"),
    "STARLIGHT_MEMORY_DB": str(_TMP / "hybrid-memory" / "hybrid_memory.db"),
    "STARLIGHT_MEMORY_VAULT": str(_TMP / "vault"),
    "STARLIGHT_MEMORY_ARCHIVE": str(_TMP / "conversations.jsonl"),
    "STARLIGHT_CONSOLIDATOR_AUTO": "0",
    "STARLIGHT_EMBED_DISABLE": "1",
})
for _name in ("STARLIGHT_LOCKED", "STARLIGHT_LEGACY_PROGRAM_ROUTES",
              "STARLIGHT_BROWSER_MODE", "STARLIGHT_BROWSER_CDP",
              "STARLIGHT_PERSISTENT_BROWSER", "STARLIGHT_NEWS_FEEDS"):
    os.environ.pop(_name, None)

RESULTS = []  # (name, ok, detail, counted)


def record(name, ok, detail="", counted=True):
    RESULTS.append((name, bool(ok), str(detail)[:500], counted))
    mark = "PASS" if ok else "FAIL"
    suffix = "" if counted else " (info)"
    print(f"[{mark}]{suffix} {name}" + (f" — {detail}" if detail else ""))


def check(name, fn):
    try:
        detail = fn()
        record(name, True, detail or "")
    except AssertionError as exc:
        record(name, False, exc)
    except Exception as exc:  # keep going: one bad check must not hide the rest
        record(name, False, f"{type(exc).__name__}: {exc}")


# Imported after env isolation.
import power_modes  # noqa: E402
import voice_controls  # noqa: E402
import wake_lock as W  # noqa: E402
from brain import autopilot, frontend, self_control, spark_context  # noqa: E402
from brain import universal as U, provider as P  # noqa: E402
from desktop import access, cdp_browser as CB, os_control  # noqa: E402
from desktop import screen_vision as SV, system_care  # noqa: E402

system_care.DATA_ROOT = _TMP / "data"
system_care.DATA_ROOT.mkdir(parents=True, exist_ok=True)
os_control.SFX_DIR = _TMP / "sfx"
access.set_mode("full")

# (text, route, domains, tool Spark routing must include)
UTTERANCES = [
    ("hello", "converse", [], None),
    ("tell me a joke", "converse", [], None),
    ("what is my battery level", "converse", [], None),
    ("unlock", "converse", [], None),
    ("what time is it", "quick", [], "get_time"),
    ("switch to power save mode", "quick", [], "assistant"),
    ("turn off stt", "quick", [], "assistant"),
    ("turn off tts", "quick", [], "assistant"),
    ("turn on llm", "quick", [], "assistant"),
    ("switch to jarvis persona", "quick", [], "assistant"),
    ("switch to moonlight persona", "quick", [], "assistant"),
    ("switch to zero two persona", "quick", [], "assistant"),
    ("reset persona", "quick", [], "assistant"),
    ("lock yourself until I say north star", "quick", [], "assistant"),
    ("turn volume down", "worker", ["os_control"], "os_control"),
    ("set volume to 30", "worker", ["os_control"], "os_control"),
    ("increase brightness to 50", "worker", ["os_control"], "os_control"),
    ("show notifications", "worker", ["os_control"], "os_control"),
    ("show my notifications", "worker", ["os_control"], "os_control"),
    ("connect to wifi", "worker", ["os_control"], "os_control"),
    ("scan bluetooth", "worker", ["os_control"], "os_control"),
    ("set an alarm for 10 minutes", "worker", ["alarms"], "alarms"),
    ("snooze my alarm", "worker", ["alarms"], "alarms"),
    ("list my alarms", "worker", ["alarms"], "alarms"),
    ("cancel my alarm", "worker", ["alarms"], "alarms"),
    ("run a system scan", "worker", ["system_care"], "system_care"),
    ("clean temp files", "worker", ["system_care"], "system_care"),
    ("free up space", "worker", ["system_care"], "system_care"),
    ("show that in the canvas", "worker", ["canvas"], "canvas"),
    ("render a markdown report", "worker", ["canvas"], "canvas"),
    ("put the picture on the overlay", "worker", ["canvas"], "canvas"),
    ("open the canvas", "worker", ["canvas"], "canvas"),
    ("hide the canvas", "worker", ["canvas"], "canvas"),
    ("dock the canvas to the right", "worker", ["canvas"], "canvas"),
    ("what's on my screen", "worker", ["screen_vision"], "screen_vision"),
    ("read my screen", "worker", ["screen_vision"], "screen_vision"),
    ("describe the active window", "worker", ["screen_vision"], "screen_vision"),
    ("read this screen", "worker", ["screen_vision"], "screen_vision"),
    ("give me my daily briefing", "worker", ["briefing"], "briefing"),
    ("what's in the news", "worker", ["briefing"], "briefing"),
    ("what's the news", "worker", ["briefing"], "briefing"),
    ("take a page snapshot", "worker", ["browser"], "browser"),
    ("click the button ref e12", "worker", ["browser"], "browser"),
    ("snapshot the page", "worker", ["browser"], "browser"),
    ("reload the page", "worker", ["browser"], "browser"),
    ("write a report about the system", "worker", [], "write_file"),
    ("render the disk usage report", "worker", ["canvas"], "canvas"),
    ("show the disk usage", "worker", [], "system_status"),
    ("show a markdown report", "worker", ["canvas"], "canvas"),
    ("system scan", "worker", ["system_care"], "system_care"),
]


def final(text):
    return {"message": {"content": text}, "finish_reason": "stop"}


class Fake:
    bundled = False
    name = "local"
    model = "fake"
    context = 32768

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.requests = []

    def request(self, messages, schemas, *a, **k):
        self.requests.append((messages, schemas))
        return next(self.answers)


class SparkFake(P.Provider):
    def __init__(self, *answers):
        super().__init__("local", "http://127.0.0.1:8081/v1", "spark-x2.6-4b",
                         "", 32768, False, True)
        self.answers = iter(answers)
        self.requests = []

    def request(self, messages, schemas, *a, **k):
        self.requests.append((messages, schemas))
        return next(self.answers)

    def count_input_tokens(self, messages, schemas, reasoning):
        return 10


def run_generate(provider, text):
    original = P.configured
    P.configured = lambda mode: provider
    try:
        U.reset_meta()
        return "".join(U.generate(text, "moonlight", [], _TMP / "history",
                                  speaker="starlight", mode="local"))
    finally:
        P.configured = original


# ── offline checks ────────────────────────────────────────────────
def check_routing_matrix():
    bad = []
    for text, route, domains, tool in UTTERANCES:
        if frontend.classify(text) != route:
            bad.append(f"{text!r} route={frontend.classify(text)}!={route}")
        if U.phase1_domains(text) != domains:
            bad.append(f"{text!r} domains={U.phase1_domains(text)}!={domains}")
        names = [s["function"]["name"]
                 for s in spark_context.routed_schemas(text, U.CATALOG)]
        if len(names) > 4:
            bad.append(f"{text!r} spark schemas {len(names)} > 4")
        if tool is not None and tool not in names:
            bad.append(f"{text!r} spark {names} missing {tool}")
    assert not bad, "; ".join(bad[:8])
    return f"{len(UTTERANCES)} utterances: route+domains exact, Spark <=4 schemas"


def check_converse_zero():
    import realtime_voice
    seen = []

    class StreamFake:
        name = "local"
        model = "fake-local"

        def request_stream(self, messages, schemas, deep, limit, timeout, **kw):
            seen.append(schemas)
            if kw.get("on_content"):
                kw["on_content"]("Hello there.")
            return {"message": {"content": "Hello there."},
                    "finish_reason": "stop", "prompt_tokens": 12}

    saved = (frontend._resolve_provider, frontend.build_messages,
             realtime_voice.get_mode, frontend.experience.record_async)
    frontend._resolve_provider = lambda cloud: StreamFake()
    frontend.build_messages = lambda *a, **k: [
        {"role": "system", "content": "S"}, {"role": "user", "content": "hello"}]
    realtime_voice.get_mode = lambda: "local"
    frontend.experience.record_async = lambda *a, **k: None
    try:
        out = "".join(frontend._converse("hello", "moonlight", [],
                                         _TMP / "history", "starlight", None))
    finally:
        (frontend._resolve_provider, frontend.build_messages,
         realtime_voice.get_mode, frontend.experience.record_async) = saved
    assert out.strip() == "Hello there." and seen == [[]], (out, seen)
    return "converse provider request carried 0 tool schemas"


def check_generate_caps():
    cases = [
        ("set volume to 30", "os_control"), ("set an alarm for 10 minutes", "alarms"),
        ("run a system scan", "system_care"), ("show a markdown report", "canvas"),
        ("what's on my screen", "screen_vision"),
        ("give me my daily briefing", "briefing"), ("take a page snapshot", "browser"),
    ]
    for text, tool in cases:
        local = Fake(final("Done."))
        assert run_generate(local, text) == "Done."
        names = [s["function"]["name"] for s in local.requests[0][1]]
        assert names == [tool], (text, names)
        spark = SparkFake(final("Done."))
        assert run_generate(spark, text) == "Done."
        for _msgs, schemas in spark.requests:
            snames = [s["function"]["name"] for s in schemas]
            assert len(snames) <= 4 and tool in snames, (text, snames)
    # Self-control turns never reach the model; the routed schema is the
    # compact assistant projection and never contains the lock phrase.
    selected = spark_context.routed_schemas(
        "lock yourself until I say north star", U.CATALOG)
    assert [s["function"]["name"] for s in selected] == ["assistant"]
    assert "north star" not in json.dumps(selected).casefold()
    return "local turns send 1 relevant schema; Spark turns stay <=4"


def check_prompt_order():
    import persona
    saved_ctx, saved_hist = frontend._owner_context, frontend.history_pairs
    frontend._owner_context = lambda *a, **k: ["saved fact"]
    frontend.history_pairs = lambda *a, **k: []
    try:
        for preset in ("jarvis", "moonlight", "zero_two", "mi", "cat"):
            persona.set_preset(preset)
            system = frontend.build_messages("hello", "moonlight", [], None)[0]["content"]
            assert (system.index("# Persona") < system.index("# History")
                    < system.index("# Memory")
                    < system.index("# Tool Calling Rules")), preset
            worker = U.messages_for("hello", "moonlight", [],
                                    _TMP / "history", True, False)[0]["content"]
            assert (worker.index("# Persona") < worker.index("# History")
                    < worker.index("# Memory")
                    < worker.index("# Tool Calling Rules")), preset
    finally:
        frontend._owner_context, frontend.history_pairs = saved_ctx, saved_hist
        try:
            persona.set_preset("default")
        except Exception:
            pass
    return "Persona -> History -> Memory -> Tool Schemas for all 5 personas"


def check_wifi_monitor_refused():
    for args in ({"action": "wifi_monitor"}, {"action": "wifi", "value": "monitor"},
                 {"action": "bluetooth_list", "value": "monitor"}):
        result = os_control.dispatch(args)
        assert result["status"] == "error" and result["verified"] is False, args
        assert result["data"]["supported"] is False, args
        assert result["data"]["execution_started"] is False, args
    return "Wi-Fi/bluetooth monitor refused before any execution"


def check_clean_temp():
    for target in ("pacman -Scc", "/tmp/x", "~/.cache/other-app"):
        assert system_care.classify_blocker(target), target
        result = system_care.clean_temp(dry_run=True, targets=[target], approved=True)
        assert result["status"] == "error" and result["verified"] is False, target
    preview = system_care.clean_temp(targets=["starlight-logs"])
    assert preview["data"]["dry_run"] is True and preview["data"]["deleted"] is False
    denied = system_care.clean_temp(dry_run=False, targets=["starlight-logs"],
                                    approved=False)
    assert denied["status"] == "error" and denied["data"]["approval_required"] is True
    return "dry-run default; unapproved delete refused; dangerous targets blocked"


def check_screen_guard():
    saved = SV._screen_locked
    try:
        SV._screen_locked = lambda window=None: (True, "Hyprland screen is locked.")
        assert "locked" in SV.privacy_guard({"class": "firefox", "title": "Docs"})
        assert "locked" in SV.privacy_guard(
            {"class": "firefox", "title": "Docs"}, allow_sensitive=True)
        SV._screen_locked = lambda window=None: (False, None)
        for window in ({"class": "pinentry", "title": "GPG"},
                       {"class": "polkit", "title": "Authentication Required"},
                       {"class": "firefox", "title": "Sign in"}):
            assert "Sensitive window blocked" in SV.privacy_guard(window), window
        assert SV.privacy_guard({"class": "firefox", "title": "Docs"}) is None
    finally:
        SV._screen_locked = saved
    return "locked/sensitive/password/polkit windows refused"


def check_cdp():
    assert CB.validate_endpoint("http://127.0.0.1:9222") == "http://127.0.0.1:9222"
    for bad in ("https://127.0.0.1:9222", "http://localhost:9222",
                "http://127.0.0.1:9999", "http://user:pw@127.0.0.1:9222", ""):
        try:
            CB.validate_endpoint(bad)
        except ValueError:
            continue
        raise AssertionError(f"endpoint accepted: {bad!r}")
    cleaned = CB._redact_text({"x": ["secret-value"]}, "secret-value")
    assert "secret-value" not in json.dumps(cleaned)
    argv = CB.build_launch_argv("/usr/bin/chromium", _TMP / "profile")
    assert "--remote-debugging-address=127.0.0.1" in argv
    assert "--disable-gpu-compositing" in argv
    return "CDP loopback-only endpoint; secrets redacted; GPU compositing off"


def check_autopilot():
    assert autopilot.DEFAULT_CONFIG["quiet_hours"] == "23:00-07:30"
    assert autopilot.DEFAULT_CONFIG["vram_warn_mib"] == 5650
    assert autopilot.in_quiet_hours(datetime(2026, 12, 20, 23, 30), "23:00-07:30")
    assert autopilot.in_quiet_hours(datetime(2026, 12, 20, 3, 0), "23:00-07:30")
    assert not autopilot.in_quiet_hours(datetime(2026, 12, 20, 12, 0), "23:00-07:30")

    clean = {"disk_free_pct": 50.0, "vram_used_mib": 4000, "gpu_temp_c": 45.0,
             "battery_pct": 80, "battery_plugged": True, "failed_units": []}
    assert autopilot.anomalies(clean, dict(autopilot.DEFAULT_CONFIG)) == []
    breach = {**clean, "gpu_temp_c": 95.0}
    assert [i["key"] for i in autopilot.anomalies(
        breach, dict(autopilot.DEFAULT_CONFIG))] == ["gpu_temp"]
    assert autopilot.anomalies({**clean, "battery_pct": 5, "battery_plugged": True},
                               dict(autopilot.DEFAULT_CONFIG)) == []

    spoken = []
    auto = autopilot.Autopilot(
        now_fn=lambda: datetime(2026, 12, 20, 9, 0),
        config_path_override=_TMP / "autopilot.json",
        state_path_override=_TMP / "autopilot_state.json",
        wake_lock_check=lambda: False, speech_blocked_check=lambda: False,
        power_llm_enabled=lambda: True, power_transitioning=lambda: False,
        briefing_fn=lambda scope: {"status": "completed", "verified": True,
                                   "spoken": "Morning. All clear.",
                                   "canvas": {"verified": True}},
        earcon_fn=lambda cue: None)
    first = auto.morning_briefing(spoken.append, now=datetime(2026, 12, 20, 9, 0))
    assert first is not None and first["canvas"]["verified"] is True
    assert auto.morning_briefing(spoken.append,
                                 now=datetime(2026, 12, 20, 9, 0)) is None
    alerts = auto.check_anomalies(breach, speak_fn=spoken.append,
                                  now=datetime(2026, 12, 20, 9, 5))
    assert len(alerts) == 1 and len(spoken) == 2
    assert auto.check_anomalies(breach, speak_fn=spoken.append,
                                now=datetime(2026, 12, 20, 9, 10)) == []
    return "defaults, quiet-hours wrap, once/day briefing, threshold+cooldown alerts"


def check_wake_lock_suppression():
    W._DEFAULT = None
    power_modes._DEFAULT = None
    self_control._MODE_CACHE = None
    gate = W.controller()

    def missing(*a, **k):
        raise ImportError("mock spotter")
    gate.factory = missing
    try:
        gate.lock("verification phrase")
        assert W.locked() is True
        assert "verification phrase" not in json.dumps(gate.status()).casefold()
        semantic, live = voice_controls.public_audio_stats(
            {"transcript": "verification phrase"}, {"last_final": "words"})
        assert semantic["transcript"] == "" and live["last_final"] == ""
        calls = []
        auto = autopilot.Autopilot(
            config_path_override=_TMP / "wl-autopilot.json",
            state_path_override=_TMP / "wl-state.json",
            briefing_fn=lambda scope: calls.append(scope) or {
                "status": "completed", "verified": True, "spoken": "Hi."})
        assert auto.morning_briefing(lambda text: None,
                                     now=datetime(2026, 12, 20, 9, 0)) is None
        assert calls == []
        assert list(U.generate("hello", "moonlight", [], None)) == []
    finally:
        try:
            gate.unlock(restore=False)
        except Exception:
            pass
        W._DEFAULT = None
    return "locked gate suppresses speech/generation; phrase never published"


def check_cli():
    from cli import jarvis_commands as JC
    calls = []

    def fake(path, *, payload=None, timeout=5, control=False, **kw):
        calls.append({"path": path, "payload": payload, "control": control})
        if path == "/power/status":
            return {"ok": True, "power_mode": "boost",
                    "wake_lock": {"locked": False}, "persona": "jarvis",
                    "canvas": {"visible": True, "mode": "detached"}}
        if path == "/look":
            return {"status": "empty", "verified": False}
        return {"status": "completed", "verified": True, "message": "ok"}

    original = JC.request_json
    JC.request_json = fake
    try:
        assert JC.main(["power", "save"]) == 0
        assert calls[-1]["payload"] == {"mode": "power_save"}
        assert JC.main(["power", "stt-off"]) == 0
        assert calls[-1]["payload"] == {"mode": "stt_off"}
        assert JC.main(["power", "status"]) == 0
        assert JC.main(["canvas", "dock", "right"]) == 0
        assert calls[-1]["payload"] == {"action": "dock", "dock": "right"}
        assert JC.main(["canvas", "dock", "left"]) == 2
        assert JC.main(["scan", "quick"]) == 0
        assert JC.main(["look"]) == 3  # empty look is a distinct outcome
        assert JC.main(["bogus"]) == 2
        assert JC._print_receipt({"status": "completed", "verified": True,
                                  "canvas": {"verified": False}}) == 3
    finally:
        JC.request_json = original
    return "power/lock/canvas/scan/look dispatch + receipt exit codes"


def check_artifacts():
    hypr = (ROOT / "docs" / "HYPRLAND_JARVIS.conf").read_text(encoding="utf-8")
    for bind in ("SUPER ALT, J", "SUPER ALT, H", "SUPER ALT, P",
                 "SUPER ALT, L", "SUPER ALT, V"):
        assert bind in hypr, bind
    assert "windowrulev2" in hypr and "starlight-canvas" in hypr
    launcher = ROOT / "bin" / "starlight-canvas"
    assert launcher.is_file() and os.access(launcher, os.X_OK)
    assert "canvas.window" in launcher.read_text(encoding="utf-8")
    assert os.access(ROOT / "bin" / "starlight", os.X_OK)
    shell = (VOICE / "canvas" / "server.py").read_text(encoding="utf-8")
    for chip in ("chip-power", "chip-lock", "chip-persona"):
        assert chip in shell, chip
    for path in ("data/starlight_alarms.db", "data/notifications_ring.jsonl",
                 "data/canvas_reports/x.html", "data/sfx/x.wav"):
        proc = subprocess.run(["git", "check-ignore", "-q", path],
                              cwd=ROOT, capture_output=True)
        assert proc.returncode == 0, f"not gitignored: {path}"
    return "Hyprland rules/binds, launchers, Canvas header chips, gitignore"


def check_zero_vram_modules():
    forbidden = {"torch", "transformers", "llama_cpp", "onnxruntime",
                 "tensorflow", "jax", "cupy", "vllm", "whisper"}
    for rel in ("brain/autopilot.py", "desktop/screen_vision.py",
                "desktop/cdp_browser.py", "brain/briefing.py",
                "canvas/server.py", "canvas/handoff.py"):
        tree = ast.parse((VOICE / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {a.name.split(".")[0] for a in node.names}
                assert not (roots & forbidden), (rel, roots & forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, rel
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in ("system", "popen"), rel
    return "Canvas/KWS/Autopilot/screen/browser modules import no GPU stacks"


# ── live read-only checks ─────────────────────────────────────────
def run_cmd(argv, timeout=10, env=None):
    proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          env=env)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def live_services():
    # systemctl --user needs the real session bus, not the isolated tmp dir.
    env = dict(os.environ)
    if _REAL_RUNTIME_DIR:
        env["XDG_RUNTIME_DIR"] = _REAL_RUNTIME_DIR
    units = ("starlight-llm", "starlight-asr", "starlight-ggml-tts",
             "starlight-voice-loop", "omniroute")
    states = {}
    for unit in units:
        code, out, err = run_cmd(["systemctl", "--user", "is-active", f"{unit}.service"],
                                 env=env)
        states[unit] = out or f"rc={code} {err}"
    bad = {u: s for u, s in states.items() if s != "active"}
    # starlight-canvas is on-demand: report truthfully, do not fail on it.
    _code, canvas_state, _ = run_cmd(
        ["systemctl", "--user", "is-active", "starlight-canvas.service"], env=env)
    record("live: starlight-canvas (on-demand, informational)",
           True, f"state={canvas_state or 'unknown'}", counted=False)
    assert not bad, "; ".join(f"{u}={s}" for u, s in bad.items())
    return ", ".join(f"{u}=active" for u in units)


def live_gpu():
    code, out, err = run_cmd([
        "nvidia-smi", "--query-gpu=memory.used,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits"])
    assert code == 0 and out, err
    used_s, total_s, temp_s = [p.strip() for p in out.splitlines()[0].split(",")]
    used, total, temp = int(used_s), int(total_s), float(temp_s)
    assert used <= 5350, f"boost VRAM {used} MiB > 5350 MiB budget"
    _c, procs, _e = run_cmd([
        "nvidia-smi", "--query-compute-apps=process_name,used_memory",
        "--format=csv,noheader"])
    offenders = [line for line in procs.splitlines()
                 if any(tok in line.casefold()
                        for tok in ("canvas", "sherpa", "kws"))]
    assert not offenders, f"Canvas/KWS consuming VRAM: {offenders}"
    return (f"VRAM {used}/{total} MiB (budget 5350), GPU {temp:.0f}C; "
            f"processes: {procs.replace(chr(10), '; ') or 'none'}")


def live_loopback():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get(path):
        with opener.open(f"http://127.0.0.1:8760{path}", timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    status, health = get("/health")
    assert status == 200 and health.get("status") == "ok", health
    status, power = get("/power/status")
    assert status == 200, power
    for key in ("power_mode", "wake_lock", "persona", "canvas", "autopilot"):
        assert key in power, f"/power/status missing {key}"
    status, stats = get("/stats")
    assert status == 200, "stats"
    for key in ("power_mode", "active_persona", "wake_lock", "canvas", "autopilot"):
        assert key in stats, f"/stats missing {key}"
    return (f"health ok; power_mode={power.get('power_mode')}, "
            f"persona={power.get('persona')}, locked={power['wake_lock'].get('locked')}")


def live_git_and_packages():
    code, status_out, _ = run_cmd(["git", "status", "--porcelain"])
    assert code == 0
    count = len([l for l in status_out.splitlines() if l.strip()])
    record("live: git working tree (informational)", True,
           f"{count} uncommitted entries (Phases 1-5 not yet committed)",
           counted=False)
    for path in ("data/starlight_alarms.db", "data/notifications_ring.jsonl",
                 "data/canvas_reports/x.html", "data/sfx/x.wav"):
        proc = subprocess.run(["git", "check-ignore", "-q", path],
                              cwd=ROOT, capture_output=True)
        assert proc.returncode == 0, f"runtime artifact not ignored: {path}"
    missing = []
    for pkg in ("gtk4-layer-shell", "webkitgtk-6.0"):
        code, _out, _err = run_cmd(["pacman", "-Q", pkg])
        if code != 0:
            missing.append(pkg)
    assert not missing, (
        "missing Arch packages: " + ", ".join(missing)
        + " — install: pacman -S gtk4-layer-shell webkitgtk-6.0")
    return "runtime artifacts gitignored; gtk4-layer-shell + webkitgtk-6.0 installed"


def run_pytest():
    python = "/opt/starlight-venvs/moonlight-v2/bin/python3"
    if not os.path.exists(python):
        python = sys.executable
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{VOICE}:{ROOT / 'engines' / 'tts'}:{ROOT}"
    proc = subprocess.run(
        [python, "-m", "pytest", "engines/voice/tests/test_jarvis_phase5_e2e.py", "-q"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=600)
    tail = (proc.stdout or "").strip().splitlines()[-1:] or ["no output"]
    assert proc.returncode == 0, (proc.stdout or "")[-2000:] + (proc.stderr or "")[-500:]
    return tail[0]


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    live = "--live-readonly" in args or "--all" in args
    pytest_run = "--pytest" in args or "--all" in args
    unknown = [a for a in args if a not in ("--live-readonly", "--pytest", "--all",
                                            "--offline")]
    if unknown:
        print(f"Unknown arguments: {unknown}", file=sys.stderr)
        print("Usage: verify_jarvis_e2e.py [--offline] [--live-readonly] [--pytest] [--all]",
              file=sys.stderr)
        return 2

    print("== Starlight Phase 5 E2E verifier (offline, isolated) ==")
    for name, fn in (
            ("routing audit matrix (50 utterances)", check_routing_matrix),
            ("converse zero-schema guarantee", check_converse_zero),
            ("generate schema caps (local + Spark)", check_generate_caps),
            ("prompt section order (5 personas)", check_prompt_order),
            ("security: Wi-Fi monitor refusal", check_wifi_monitor_refused),
            ("security: clean_temp dry-run/allowlist", check_clean_temp),
            ("security: screen privacy guard", check_screen_guard),
            ("security: CDP loopback + redaction", check_cdp),
            ("autopilot behaviour", check_autopilot),
            ("wake-lock speech suppression", check_wake_lock_suppression),
            ("CLI dispatch + receipt codes", check_cli),
            ("packaged artifacts + gitignore", check_artifacts),
            ("zero-VRAM module audit", check_zero_vram_modules)):
        check(name, fn)

    if live:
        print("== Live read-only probes (GETs + host queries only) ==")
        check("live: core services active", live_services)
        check("live: boost VRAM <= 5350 MiB, Canvas/KWS 0 MiB", live_gpu)
        check("live: loopback health/power/status sync", live_loopback)
        check("live: gitignore + Canvas Arch packages", live_git_and_packages)

    if pytest_run:
        print("== Phase 5 pytest suite ==")
        check("pytest: test_jarvis_phase5_e2e.py", run_pytest)

    passed = sum(1 for _n, ok, _d, counted in RESULTS if counted and ok)
    failed = [(n, d) for n, ok, d, counted in RESULTS if counted and not ok]
    print(f"== Summary: {passed} passed, {len(failed)} failed ==")
    for name, detail in failed:
        print(f"  FAIL {name}: {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
