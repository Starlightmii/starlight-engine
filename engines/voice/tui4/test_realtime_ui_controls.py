"""Regression coverage for the completed Starlight UI controls."""
import asyncio
from types import SimpleNamespace
from threading import Event
from unittest.mock import Mock
from engines.voice.tui4.app import StarlightApp
from engines.voice.tui4.pages.memory import MemoryPage
from engines.voice.tui4.pages import settings, settings_kit
from engines.voice.tui4 import app as app_module
from engines.voice.tui4.test_snapshots import _patch_canned_engine

def test_recall_parses_real_catalog_response():
    payload = {"results": "  → Starlight Engine Monorepo (project) — Wiki/Projects/Starlight-Engine-Monorepo.md\n  → Another page — Wiki/Concepts/another.md"}
    assert MemoryPage.parse_recall(payload) == [
        {"title": "Starlight Engine Monorepo (project)", "path": "Wiki/Projects/Starlight-Engine-Monorepo.md"},
        {"title": "Another page", "path": "Wiki/Concepts/another.md"}]
    assert MemoryPage.parse_recall({"results": "No matching pages."}) == []

def test_local_realtime_preset_has_required_policy():
    bundle = dict((key,value) for key,value,_ in settings.PRESET_BUNDLES["realtime"])
    assert bundle["llm_mode"] == "local"
    assert bundle["wake"] == "listen-all"
    assert bundle["verify_on"] == bundle["heartbeat"] == "off"
    assert bundle["asr_stream"] == bundle["tts_streaming"] == "on"

def test_settings_enter_dispatches_selected_action(monkeypatch):
    dispatched=[]
    monkeypatch.setattr(settings_kit.SettingsKitPage, "_apply_key",
                        lambda self, key: dispatched.append(key))
    page=settings_kit.SettingsKitPage()
    page._visible_specs=[{"key":"llm_mode"},{"key":"chat_speak"}]
    page._sel=1
    page.action_set_apply()
    assert dispatched==["chat_speak"]

def test_stt_clear_empties_real_transcripts(monkeypatch):
    _patch_canned_engine(monkeypatch)
    async def run():
        app=StarlightApp(no_login=True)
        async with app.run_test(size=(120,40)) as pilot:
            app.action_page("stt")
            await pilot.pause(.15)
            page=app.query_one("#page-stt")
            page._st.finals.append(("test only", 123, "12:00"))
            page._st.n_finals=1
            page.action_clear()
            assert not page._st.finals
            assert page._base_finals==1
    asyncio.run(run())

def test_leaving_stt_releases_same_owner(monkeypatch):
    monkeypatch.setenv("TUI4_FROZEN", "0")
    done=Event()
    calls=[]
    def post(path,payload):
        calls.append((path,payload))
        done.set()
        return {}
    monkeypatch.setattr(app_module,"_post",post)
    fake=SimpleNamespace(_mic_muted=False,_exiting=False)
    StarlightApp._panel_mic(fake,"dash")
    assert done.wait(2)
    assert calls==[("/config",{"mic_muted":False,"owner":"tui4:stt"})]
