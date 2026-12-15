from .pages import settings,dash
from .pages.settings_kit import SettingsKitPage


def test_dashboard_uses_detected_model_and_not_old_alias():
    p={"provider":"local","model":"fixed-alias","display_model":"new-model","state":"ready"}
    assert dash._llm_model({"activity":{"provider":p}})=="new-model"
    assert dash._llm_model({"activity":{"provider":{"provider":"local","state":"unavailable"}}})=="Local model unavailable"


def test_settings_reads_model_context_and_status():
    d={"state":"ready","model":"model-id","display_model":"weights-v2","context":16384,"native_tools":True,"models":["model-id"]}
    values=settings.local_model_values(d)
    assert values["llm_detected_model"]=="weights-v2"
    assert values["llm_detected_context"]=="16,384 tokens"
    assert values["llm_detected_id"]=="model-id"
    assert values["llm_available_models"]=="model-id"
    bad=settings.local_model_values({"state":"unavailable","error":"HTTP 503","model":"old","context":8192})
    assert bad["llm_detected_model"]=="Unavailable"
    assert bad["llm_detected_context"]=="Unknown"


def test_model_picker_preserves_exact_ids_and_auto():
    assert settings.model_choices({"models":["LFM2.5-1.2B","Qwen3.5/0.8B","LFM2.5-1.2B"]})==["auto","LFM2.5-1.2B","Qwen3.5/0.8B"]
    assert settings.model_choices({"models":["new"]},"old")==["auto","new","old"]


def test_active_task_model_wins_over_new_selection():
    p={"provider":"local","model":"next","display_model":"new-weights","state":"ready"}
    a={"model":"previous","display_model":"active-weights","updated":1}
    assert dash._llm_model({"activity":{"provider":p,"active":[a]}})=="active-weights"


async def _exercise_picker():
    from textual.app import App
    class PickerApp(App):
        def on_mount(self):
            self.result=None
            self.push_screen(settings.LocalModelPicker({"models":["first-model","second-model"],"base_url":"http://127.0.0.1:8081/v1"},"auto"),self.selected)
        def selected(self,result):
            self.result=result
    app=PickerApp()
    async with app.run_test(size=(110,36)) as pilot:
        await pilot.pause()
        await pilot.press("down","down","enter")
        await pilot.pause()
        assert app.result=="second-model"


def test_real_textual_model_picker_keyboard_selection():
    import asyncio
    asyncio.run(_exercise_picker())


def test_picker_fetches_current_registry_after_endpoint_edit(monkeypatch):
    captured=[]
    class App:
        def call_from_thread(self,func,*args):
            return func(*args)
        def push_screen(self,screen,done):
            captured.append(screen)
    monkeypatch.setattr(settings,"_get",lambda path:{"llm":{
        "local_model":"auto",
        "local_model_status":{"base_url":"http://127.0.0.1:8089/v1","state":"ready","models":["new-server-model"]}}})
    assert settings._edit_llm_endpoint("llm_local_model","old-model",App()).startswith("editing")
    assert isinstance(captured[0],settings.LocalModelPicker)
    assert captured[0]._values==["auto","new-server-model"]
