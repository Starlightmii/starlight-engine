"""Responsive UI regressions. Engine, systemd, vault and audio are local fixtures."""
import asyncio
import subprocess
import threading
from types import SimpleNamespace

import pytest
from textual.widgets import DataTable, Input, Static

from . import boot, fx, lightfield, theme
from .app import StarlightApp, TopBar
from .exports import write_report
from .mission_strip import mission_signal
from .pages import chat, doctor, memory, settings_kit, stt, workers
from .power import input_block
from .store import STORE, alternate_route, service_port_state, service_ports
from .test_snapshots import _patch_canned_engine


@pytest.fixture
def canned(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "1")
    monkeypatch.setattr(STORE, "_m", {})
    _patch_canned_engine(monkeypatch)


def test_dashboard_never_calls_unmeasured_or_parked_services_down(canned):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 40)) as pilot:
            await pilot.pause(.2)
            page = app.query_one("#page-dash")
            STORE._set("core_up", True, "fixture")
            stats = {"ports": {8771: True, 8780: False, 8081: True, "9880": None},
                     "llm_mode": "local", "power": {"components": {"stt": False}},
                     "uptime_s": 3600, "mic_muted": True}
            STORE._set("stats", stats, "fixture")
            rail = page._rail_text(stats).plain
            assert "1 off" in rail and "sovits unknown" in rail
            assert "down" not in rail and "local 3/4" in rail
            stats["ports"]["9880"] = False
            assert "sovits :9880 down" in page._rail_text(stats).plain
            stats["asr_backend"] = "legacy"
            stats["ports"]["8765"] = True
            assert "asr-legacy still up" in page._rail_text(stats).plain
            STORE._set("asr_up", None, "fixture")
            app.query_one(TopBar).render_from(app)
            assert app._last_triad.get("asr") is None
            assert "up 1h" in str(app.query_one("#hb-right").render())
            stats["listen_all"] = True
            page._poll()
            assert "wake" not in page.query_one("#pipeline").render().plain
            stats["power"]["components"]["llm"] = False
            STORE._set("llm_up", True, "fixture")
            STORE._set("omni_up", False, "fixture")
            for mode in ("local", "omni", "both"):
                STORE._set("providers", {"mode": mode}, "fixture")
                app.query_one(TopBar).render_from(app)
                app._paint_banners()
                banners = app.query_one("#banners").items
                assert any(row[1] == "LLM is down" for row in banners) is (mode != "local")
            stats["power"]["transitioning"] = True
            assert "Switching" in page._rail_text(stats).plain
    asyncio.run(run())


def test_power_details_respect_mute_and_pending_approval():
    data = {"mic_muted": True, "power": {"requested_mode": "balanced",
                                         "wake_lock": {"listener": "cpu_kws"}}}
    assert "Mic paused" in mission_signal(True, data)[2]
    data["pending_approvals"] = [{}]
    assert "TO REVIEW" in mission_signal(True, data)[1]


def test_settings_selection_detail_and_inflight_nudge(canned, monkeypatch):
    writes = []
    released, started = threading.Event(), threading.Event()

    def deferred_nudge(key, delta):
        writes.append((key, delta))
        started.set()
        released.wait(3.)
        return "fixture complete"

    monkeypatch.setattr(settings_kit._settings, "nudge", deferred_nudge)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("f5")
            await pilot.pause(.4)
            page = app.query_one(settings_kit.SettingsKitPage)
            form = page.query_one("#set-form")
            for width, height in ((120, 40), (80, 24), (64, 20)):
                await pilot.resize_terminal(width, height)
                await pilot.pause(.25)
                selected = page.query_one(".setting.selected")
                assert selected.region.y >= form.region.y
                assert selected.region.bottom <= form.region.bottom
            await pilot.press("d")
            await pilot.pause(.15)
            assert isinstance(app.screen, settings_kit.SettingDetail)
            assert "current" in app.screen._detail.plain
            await pilot.press("escape")
            assert not writes
            try:
                page._nudge(1)
                await pilot.pause(.1)
                assert started.is_set()
                page._nudge(1)
                page._accept_rows(page._load_generation - 1, [])
                assert len(writes) == 1 and page._rows
            finally:
                released.set()
            await pilot.pause(.25)
            assert not page._writing

    asyncio.run(run())


def test_settings_build_reads_cached_telemetry_once(canned, monkeypatch):
    settings = settings_kit._settings
    page = settings_kit.SettingsKitPage()
    page._rows = [("MEMORY", "GPU memory", "—", "live", "vram"),
                  ("VOICE", "VAD backend", "—", "live", "vad_gate_backend")]
    stats = {"gpu": {"vram_used_gb": 4.75, "vram_total_gb": 6},
             "vad": {"source": "FireRed", "loaded": True}}
    STORE._set("stats", stats, "fixture")
    STORE._set("core_up", True, "fixture")
    calls = []
    original = settings._live_vals
    monkeypatch.setattr(settings, "_live_vals", lambda s: calls.append(s) or original(s))
    page._build_specs()
    assert calls == [stats]
    assert [s["value"] for s in page._specs] == ["4.8/6 GiB", "FireRed"]
    STORE._set("core_up", False, "fixture")
    page._build_specs()
    assert [s["value"] for s in page._specs] == ["—", "—"]


def test_paused_lens_is_still_and_distinct_from_offline():
    def view(mode, t, level):
        lines = lightfield.frame(52, 20, t, mode, level, theme.shell_pal(None),
                                 lightfield.Reading("Paused"), effect="prism")
        return [line.text for line in lines]
    pause = view("idle", 0, 0)
    assert pause == view("idle", 12, 1)
    assert pause != view("offline", 0, 0)
    assert sum(any("⠀" < ch <= "⣿" for ch in row) for row in pause) > 9


def test_worker_and_doctor_click_targets_follow_visible_rows(canned, monkeypatch):
    writes = []
    monkeypatch.setattr(workers.WorkersPage, "_toggle_worker", lambda *a: writes.append(a))

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f3")
            await pilot.pause(.2)
            page = app.query_one(workers.WorkersPage)
            table = page.query_one("#svc-table", DataTable)
            assert table.max_scroll_x == 0 and table.row_count == len(workers.SERVICES)
            before = len(page._hist[0])
            await pilot.click("#svc-table", offset=(6, 3))
            await pilot.pause(.1)
            assert page._sel == table.cursor_row == 2
            assert page._detail_unit == workers.SERVICES[2][2]
            await pilot.press("up", "up")
            assert page._sel == 0 and len(page._hist[0]) == before
            await pilot.press("slash", "z", "z", "full_stop", "z")
            await pilot.pause(.1)
            assert page._filter == "zz.z" and not page._sel_visible()
            assert "zz.z" in str(page.query_one("#svc-col").border_title)
            assert "keep filter" in str(app.query_one("#cb-keys").render())
            assert page._detail_unit is None
            await pilot.click("#cb-keys", offset=(2, 0))
            assert not page._filter_open and page._filter == "zz.z"
            await pilot.press("enter")
            assert not writes
            await pilot.press("escape", "f6")
            await pilot.pause(.2)
            doctor = app.query_one("#page-doctor")
            checks = doctor.query_one("#checks", DataTable)
            assert checks.region.height >= 6 and checks.max_scroll_x == 0
            await pilot.click("#checks", offset=(7, 3))
            await pilot.pause(.1)
            assert checks.cursor_row == doctor._cursor == 2
            await pilot.press("down", "d")
            assert doctor._cursor == 3 and doctor._detail
            assert not writes
            await pilot.resize_terminal(130, 42)
            await pilot.pause(.3)
            assert checks.cursor_row == doctor._cursor
            assert checks.max_scroll_x == 0
    asyncio.run(run())


def test_worker_tail_wraps_and_paused_rows_reflow_without_a_reread(canned, monkeypatch):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f3")
            await pilot.pause(.3)
            page = app.query_one(workers.WorkersPage)
            log = page.query_one("#svc-log")
            assert log.max_scroll_x == 0 and log.max_scroll_y > 0
            narrow_lines = len(log.lines)
            assert any("0.0003" in line.text for line in log.lines)
            await pilot.press("pageup")
            await pilot.pause(.2)
            assert not page._follow and log.scroll_y < log.max_scroll_y
            assert "resume log" in str(app.query_one("#cb-keys").render())
            requests = []
            monkeypatch.setattr(page, "_read_journal", requests.append)
            await pilot.resize_terminal(168, 44)
            await pilot.pause(.3)
            assert not requests and not page._follow and log.max_scroll_x == 0
            assert 0 < len(log.lines) < narrow_lines
            await pilot.press("l", "down", "down")
            assert requests == [0] and page._journal_next == 2
            page._accept_journal(0, [("00:01", "WARN", "test", "stale unit")])
            assert not log.lines and requests == [0, 2]
            page._accept_journal(2, [("00:02", "INFO", "test", "selected unit")])
            assert "selected unit" in log.lines[0].text and not page._journal_running
    asyncio.run(run())


def test_partial_systemd_results_match_units_and_never_invent_gpu(monkeypatch):
    monkeypatch.delenv("TUI4_FROZEN", raising=False)
    monkeypatch.setattr(STORE, "_m", {})
    def probe(command, **kw):
        if command[0] == "nvidia-smi":
            raise FileNotFoundError
        assert command[:3] == ["systemctl", "--user", "show"]
        return SimpleNamespace(stdout="Id=starlight-asr.service\nActiveState=failed\n\n"
                                      "Id=starlight-engine.service\nActiveState=active\n")
    monkeypatch.setattr(subprocess, "run", probe)
    info, states, vram = workers.WorkersPage()._probe()
    assert not info[0] and states[:4] == ["unknown", "active", "unknown", "failed"]
    assert not vram
    event = '{"PRIORITY":"6","MESSAGE":"22:15:37 [moonlight.consolidator] WARNING: watcher error"}'
    assert workers.parse_journal(event)[0][1:] == ("WARN", "consolidator", "watcher error")


def test_inflight_observation_cannot_arm_a_second_service_action(monkeypatch):
    page = workers.WorkersPage()
    refresh = []
    monkeypatch.setattr(page, "_read_services", lambda: refresh.append(True))
    page._reading = True
    page.services_changed()
    assert page._read_again and not refresh
    page._accept_probe(page._changed_at - .01, ([{"ActiveState": "active"}], ["active"], {}))
    assert refresh == [True] and not page._read_again
    assert page._states[0] == "unknown" and not page._measured and not page._hist


def test_diagnostic_details_and_slow_turns_fit_after_refresh(canned):
    from . import widgets
    samples = [*range(100, 1900, 100), 6200, 9100]
    assert widgets.pct(samples, .5) == 1000
    assert widgets.pct(samples, .95) == 6200
    assert widgets.pct([True, float("nan"), float("inf"), None, 0], .5) is None

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f6")
            page = app.query_one(doctor.DoctorPage)
            issue = page.query_one("#issue-card")
            before = issue.size.height
            page._rows[0]["detail"] = "Detail that wraps at the edge of the card. " * 4
            STORE._set("turns", [{"total_ms": n} for n in samples], "test")
            await pilot.press("d")
            await pilot.pause(.2)
            assert issue.size.height >= before + 4
            assert issue.region.bottom <= page.query_one("#issue").region.bottom - 1
            assert "history" in issue.render().plain
            hist = page.query_one("#latency-hist")
            assert hist.values == samples
            lines = hist.render().plain.splitlines()
            assert len(lines) <= hist.size.height
            assert "≥5 s" in lines[-1] and "2 ◂p95" in lines[-1]
            await pilot.press("d")
            await pilot.pause(.15)
            assert issue.size.height == before
    asyncio.run(run())


def test_diagnostic_pause_holds_rows_until_explicit_refresh(canned, monkeypatch):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f6")
            page = app.query_one(doctor.DoctorPage)
            old = list(page._rows)
            starts = []
            monkeypatch.setattr(page, "_recheck_worker", lambda: starts.append("read"))
            await pilot.press("w")
            assert "resume" in str(app.query_one("#cb-keys").render())
            page._commit_final([dict(old[0], name="late result")], [], {})
            assert page._rows == old
            with monkeypatch.context() as env:
                env.delenv("TUI4_FROZEN", raising=False)
                page.tick_refresh()
                assert not starts
                await pilot.press("r")
                assert starts == ["read"]
                page._commit_final([dict(old[0], name="fresh result")], [], {})
                page._sweep_done()
                assert page._rows[0]["name"] == "fresh result"
                page.tick_refresh()
                assert starts == ["read"]
                await pilot.press("w")
                assert starts == ["read", "read"] and page._watch
                assert "pause" in str(app.query_one("#cb-keys").render())
    asyncio.run(run())


def test_restart_confirmation_tracks_latest_check_and_blocks_overlap(canned, monkeypatch):
    from . import power
    calls = []
    monkeypatch.setattr(doctor.DoctorPage, "_restart", lambda _, unit: calls.append(unit))
    monkeypatch.setattr(workers.WorkersPage, "_toggle_worker", lambda *a: calls.append("F3"))
    monkeypatch.setattr(power, "send", lambda *a: calls.append("power") or "ok")

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f6")
            page = app.query_one(doctor.DoctorPage)
            unit = "starlight-voice-loop"
            row = dict(page._rows[0], name="voice-loop service", unit=unit, level="fail")
            page._commit_final([row], [], {unit: True})
            await pilot.press("enter")
            assert isinstance(app.screen, workers.ConfirmScreen)
            assert app.screen.query_one("#confirm-box").region.right <= 80
            await pilot.press("enter")  # repeated Enter cancels
            assert not calls and not app._unit_pending

            await pilot.press("enter")
            page._commit_final([dict(row, level="ok")], [], {})
            await pilot.press("y")
            assert not calls
            await pilot.press("enter")
            page._rows[0]["t"] -= 13
            await pilot.press("y")
            assert not calls
            page._commit_final([row], [], {})
            await pilot.press("enter", "y")
            assert app._unit_pending and calls == [unit]
            await pilot.press("enter", "f3", "enter")
            assert not isinstance(app.screen, workers.ConfirmScreen)
            power.launch(app, "/power balanced")
            await pilot.press("f11")
            await pilot.pause(.2)
            assert app.screen.query_one("#mode-balanced").disabled
            app.service_finished("Checking state")
            await pilot.pause(.2)
            assert not app.screen.query_one("#mode-balanced").disabled
            assert not app._unit_pending and calls == [unit]
            assert not page._restart_current(row)
    asyncio.run(run())


def test_doctor_restart_rechecks_power_and_selected_route(canned):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f6")
            page = app.query_one(doctor.DoctorPage)
            row = dict(page._rows[0], name="asr backend", unit="starlight-asr", level="warn")
            stats = {"asr_backend": "service", "power": {"components": {"stt": True}}}
            STORE._set("stats", stats, "test")
            STORE._set("core_up", True, "test")
            assert page._restart_current(row)
            stats["power"]["components"]["stt"] = False
            assert not page._restart_current(row)
            stats["power"]["components"]["stt"] = True
            stats["asr_backend"] = "legacy"
            assert not page._restart_current(row)
    asyncio.run(run())


def test_caption_and_doctor_exports_use_private_state(canned, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    folder = tmp_path / "starlight/tui"
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(90, 30)) as pilot:
            await pilot.press("f8", "x")
            assert not folder.exists()
            page = app.query_one(stt.SttPage)
            page._backend = "service · voice loop"
            page._st.finals.append(("a sample\ntranscript", -1, "01:00:02"))
            await pilot.press("x", "p", "f")
            assert "resume" in str(app.query_one("#cb-keys").render())
            assert "live view" in str(app.query_one("#cb-keys").render())
            log = folder / "stt-bench.log"
            text = log.read_text()
            assert "mode=shared" in text and "a sample transcript" in text
            assert "+-1ms" not in text and "—" in text and log.stat().st_mode & 0o777 == 0o600
            await pilot.press("f6")
            await pilot.pause(.2)
            await pilot.press("x")
            report = folder / "doctor-report.md"
            assert "Starlight diagnostics" in report.read_text()
            assert report.stat().st_mode & 0o777 == 0o600
    asyncio.run(run())
    link = folder / "redirect.log"
    target = tmp_path / "other-data"
    target.write_text("keep")
    link.symlink_to(target)
    for append in (True, False):
        with pytest.raises(OSError):
            write_report(link.name, "should not be written", append=append)
    assert target.read_text() == "keep"


def test_boot_partial_service_reply_and_silent_standby(canned, monkeypatch):
    units = boot.UNITS
    calls = []
    def show(command, **kwargs):
        calls.append(command)
        return "\n\n".join(f"Id={unit}\nActiveState={state}" for unit, state in (
            (units[3], "active"), (units[2], "inactive"), (units[1], "inactive")))
    monkeypatch.setattr(boot, "_run", show)
    STORE._set("core_up", True, "fixture")
    STORE._set("stats", {"listen_all": True, "mic_muted": True, "capture": {"running": True},
                        "vad_telemetry": {"backend": "FireRed"},
                        "power": {"components": {"tts": False, "stt": False}}}, "fixture")
    rows, _, up = boot.boot_snapshot()
    assert up and len(calls) == 1
    assert rows[0][2] == "wait"  # no LLM result
    assert rows[1][2] == rows[3][2] == rows[5][2] == "skip"
    assert "Paused" in rows[5][1] and "wake words" not in str(rows)
    assert "mic paused" in fx._summary(rows[1:], up)[1]
    assert not boot._show_by_id("ActiveState=active\n\nActiveState=inactive")


def test_doctor_uses_the_live_route_without_printing_credentials(canned, monkeypatch):
    cfg = {"mode": "both"}
    stats = {"llm_mode": "local", "activity": {"provider": {"local": {
        "state": "ready", "base_url": "http://user:secret@localhost:8081/v1?key=private",
        "display_model": "Fixture 4B"}}}}
    STORE._set("providers", cfg, "fixture")
    STORE._set("stats", stats, "fixture")
    STORE._set("core_up", True, "fixture")
    monkeypatch.setattr(doctor, "_port_open", lambda *_: False)
    assert doctor._c_llm_router()[0] == "fail"
    result = doctor._c_llm_local()
    assert result[0] == "ok" and "localhost:8081" in result[2]
    assert "secret" not in str(result) and "private" not in str(result)
    STORE._set("providers_connected", False, "fixture")
    assert doctor._c_llm_router()[0] == "ok"
    monkeypatch.setattr(STORE, "sample_age", lambda key: 10.)
    assert doctor._c_llm_router()[0] == "warn"
    stale = doctor._c_llm_local()
    assert stale[0] == "warn" and "Fixture" not in str(stale)


@pytest.mark.parametrize(("measured", "expected"), [
    (None, "unknown"), (1, "unknown"), ("true", "unknown"),
    (True, "warn"), (False, "standby"),
])
def test_sleeping_service_needs_a_real_boolean_reading(measured, expected):
    stats = {"ports": {"8780": measured}, "power": {"components": {"stt": False}}}
    assert service_port_state(stats, 8780) == expected
    stats["power"]["transitioning"] = True
    assert service_port_state(stats, 8780) == "unknown"


def test_configured_service_cannot_borrow_legacy_readiness(monkeypatch):
    seen = []
    def get(path, port, **kw):
        seen.append(port)
        return {} if port == 8766 else None
    monkeypatch.setattr(doctor, "_url", get)
    monkeypatch.setattr(doctor, "_port_open", lambda *_: False)
    assert doctor._c_parakeet({"asr_backend": "service"})[0] == "fail"
    assert seen == [8780]
    assert doctor._c_parakeet({"asr_backend": "legacy"})[0] == "ok"
    assert seen == [8780, 8766]


def test_open_asr_stream_keeps_its_route_until_it_finishes():
    stats = {"asr_backend": "legacy", "asr_endpoint": "ws://127.0.0.1:8765/ws",
             "live_asr": {"active": True, "connected": True, "active_stream_backend": "service",
                          "endpoint": "wss://alice:secret@asr.example:8780/stream?token=private"},
             "tts_endpoint": "http://localhost.example:9880", "ports": {"8780": False, "9880": False}}
    assert service_ports(stats) == (8780, 9880)
    assert alternate_route(stats, 8780) == "asr.example:8780"
    assert service_port_state(stats, 8780) == "standby"
    assert service_port_state(stats, 9880) == "standby"
    probe = doctor._alternate_probe("asr backend", stats)
    assert probe[0] == "ok" and "connected" in probe[1] and probe[-1] == ""
    assert "secret" not in str(probe) and "private" not in str(probe)
    assert doctor._alternate_probe("sovits TTS :9880", stats)[0] == "standby"
    stats["live_asr"]["active"] = False
    assert service_ports(stats) == (8765, 9880)
    assert not alternate_route(stats, 8765)
    assert doctor._alternate_probe("asr backend", stats) is None
    assert doctor._alternate_probe("asr stream :8780", stats)[0] == "standby"


def test_chat_welcome_survives_background_events_and_reflows(canned):
    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(140, 40)) as pilot:
            STORE._set("core_up", True, "fixture")
            STORE._set("stats", {"mic_muted": True}, "fixture")
            events = [{"event": "SpeechDetected", "timestamp": 1, "data": {"confidence": .6}},
                      {"event": "VoiceLoopComplete", "timestamp": 2, "data": {}},
                      {"event": "ConfigChanged", "timestamp": 3, "data": {"token": "private-sample"}},
                      {"event": "STTFinal", "timestamp": 4, "data": {"transcript": "test"}}]
            STORE._set("events", {"events": events}, "fixture")
            await pilot.press("f2")
            page = app.query_one(chat.ChatPage)
            page._poll()
            await pilot.pause(.12)
            assert page.query_one("#chat-welcome").display
            assert "microphone paused" in page._turn_cached
            assert "private-sample" not in page._card_cached
            assert "final" in page._card_cached and "transcript received" in page._card_cached
            reply = " ".join(["mock reply"] * 18)
            events.append({"event": "ReplyText", "timestamp": 5, "data": {"text": reply}})
            page._poll()
            await pilot.pause(.1)
            block = page.query_one(chat._Message)
            old_width = block.lane_width
            assert not page.query("#chat-welcome")
            await pilot.press("e")
            await pilot.pause(.12)
            assert block.lane_width > old_width
            await pilot.resize_terminal(68, 24)
            await pilot.pause(.2)
            assert 0 < block.lane_width < 68
            assert block.renderable.plain.count("reply") == 18
            assert len(page.query(chat._Message)) == 1
            STORE._set("core_up", False, "fixture")
            page._poll()
            assert "offline" in page._turn_cached
            assert page._caption is None
    asyncio.run(run())


def test_memory_matches_can_be_read_in_full_and_escape_cancels(canned, monkeypatch):
    matches = [{"title": "sample", "path": "first result"},
               {"title": "second", "path": "[red]" + "long local match " * 24}]
    monkeypatch.setattr(memory.bus, "search", lambda query: {"results": matches})

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f7")
            await pilot.pause(.2)
            page = app.query_one(memory.MemoryPage)
            field = page.query_one("#recall", Input)
            table = page.query_one("#history", DataTable)
            assert table.region.height >= 5
            await pilot.press("slash", "a", "enter")
            await pilot.pause(.25)
            assert page._hits == matches and not field.has_focus
            assert table.region.width >= 65 and table.max_scroll_x == 0
            await pilot.press("down")
            page._paint()
            assert table.cursor_row == page._hit_index == 1
            await pilot.press("enter")
            await pilot.pause(.2)
            assert isinstance(app.screen, memory.RecallDetail)
            assert app.screen._hit == matches[1]
            assert "[red]" in app.screen.query(Static).last().renderable.plain
            await pilot.press("escape")
            serial = page._recall_serial
            await pilot.press("escape")
            page._recall_done(serial, matches, "late")
            assert page._view == "memory" and not page._recall_active and not page._hits
            assert not field.value and not page.has_class("recalling")
    asyncio.run(run())


@pytest.mark.parametrize("data,label", [
    ({"mic_user_muted": True}, "Mic paused"),
    ({"mic_muted": True, "mic_muted_owner": "other"}, "Mic in use"),
    ({"capture": {"running": False}}, "Mic stopped"),
    ({"power": {"wake_lock": {"locked": True}}}, "Locked"),
    ({"voice_loop_enabled": False}, "Voice disabled"),
])
def test_blocked_audio_does_not_claim_an_active_input(data, label):
    assert input_block(data)[0] == label


def test_f8_rapid_pause_resume_ignores_late_handoff_and_never_captures_muted(monkeypatch):
    monkeypatch.delenv("TUI4_FROZEN", raising=False)
    monkeypatch.setattr(STORE, "_m", {})
    callbacks, holds, started = [], [], []
    class FakeCapture:
        def __init__(self, *args):
            pass
        def start(self):
            started.append("started")
        def interrupt(self):
            started.append("stopped")
    fake = SimpleNamespace(_mic_panel="", flash=lambda text: None,
                           _panel_mic=lambda name, bench: holds.append(bench))
    monkeypatch.setattr(stt, "ASRClient", FakeCapture)
    monkeypatch.setattr(stt, "MicCapture", FakeCapture)
    monkeypatch.setattr(stt, "call_ui", lambda app, fn, *args: fn(*args))
    page = stt.SttPage()
    monkeypatch.setattr(stt.SttPage, "app", property(lambda self: fake))
    monkeypatch.setattr(page, "_paint", lambda: None)
    monkeypatch.setattr(page._captions, "set_visible",
                        lambda want, parked=None: callbacks.append(parked))
    STORE._set("core_up", True, "test")
    STORE._set("stats", {"mic_user_muted": True}, "test")
    page.action_bench()
    assert not callbacks and not holds
    STORE._set("stats", {"mic_muted": False}, "test")
    page.action_bench()
    page.action_pause()
    page.action_pause()
    assert len(callbacks) == 2
    callbacks[0]()
    assert not holds
    callbacks[1]()
    assert holds == [True] and not started
    report = {"mic_muted": True, "mic_muted_owner": "tui4:stt", "stt_session": {"active": True}}
    monkeypatch.setattr(STORE, "current_capture", lambda after: report)
    page._check_hold()
    assert not started
    report["stt_session"]["active"] = False
    page._check_hold()
    assert started == ["started", "started"]
    page._audio_q.put_nowait(b"old audio")
    page.action_pause()
    assert page._bench_state.hidden and page._audio_q.empty() and started[-1] == "stopped"
    page.action_pause()
    page.action_bench()
    callbacks[-1]()
    assert holds == [True] and page._bench_state.hidden
