"""Phase 4 persistent loopback-CDP Chromium controller tests (no live browser)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from desktop import cdp_browser as CB

VOICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = VOICE_DIR.parents[1]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    for name in ("STARLIGHT_BROWSER_MODE", "STARLIGHT_BROWSER_CDP",
                 "STARLIGHT_PERSISTENT_BROWSER", "STARLIGHT_BROWSER_PROFILE",
                 "STARLIGHT_BROWSER_GUARD", "STARLIGHT_CANVAS_NO_SPAWN"):
        monkeypatch.delenv(name, raising=False)
    CB.reset_browser()
    yield
    CB.reset_browser()


SIMPLE_SNAPSHOT = (
    '- button "Submit" [ref=e12] [box=10,20,100,30]\n'
    '- textbox "Name" [ref=e13] [box=10,60,100,30]\n'
    '- link "Details" [ref=e14] [box=10,100,100,20]:\n'
    '  - /url: /details\n'
)
NEXT_SNAPSHOT = (
    '- heading "Next" [ref=e20] [box=10,10,200,30]\n'
    '- button "Continue" [ref=e21] [box=10,50,100,30]\n'
)


class FakeResponse:
    def __init__(self, status=200):
        self.status = status


class FakeKeyboard:
    def __init__(self):
        self.pressed = []
        self.typed = []

    def press(self, key):
        self.pressed.append(key)

    def type(self, text):
        self.typed.append(text)


class FakeMouse:
    def __init__(self):
        self.wheels = []

    def wheel(self, dx, dy):
        self.wheels.append((dx, dy))


class FakeLocator:
    def __init__(self, page, selector):
        self.page = page
        self.selector = selector

    def click(self, timeout=None):
        self.page.events.append(("click", self.selector))
        if callable(self.page.on_click):
            self.page.on_click(self.selector)

    def fill(self, text, timeout=None):
        self.page.events.append(("fill", self.selector, text))
        self.page.filled.append(text)

    def press(self, key, timeout=None):
        self.page.events.append(("press", self.selector, key))

    def get_attribute(self, name, timeout=None):
        return self.page.locator_attrs.get(self.selector, {}).get(name)

    def inner_text(self, timeout=None):
        if self.selector == "body":
            return self.page.body_text
        return self.page.locator_texts.get(self.selector, self.page.body_text)

    def text_content(self, timeout=None):
        return self.inner_text()

    def select_option(self, value=None, *, label=None, timeout=None):
        self.page.events.append(("select", self.selector, value, label))
        self.page.selected.append(value if value is not None else label)

    def scroll_into_view_if_needed(self, timeout=None):
        self.page.events.append(("scroll_into_view", self.selector))

    def screenshot(self, **kwargs):
        self.page.events.append(("locator_screenshot", self.selector, kwargs))
        return self.page.screenshot_bytes


class FakePage:
    def __init__(self, url="https://example.com/", snapshot=None, title="Example",
                 body_text="Body text"):
        self.url = url
        self.snapshot_raw = snapshot if snapshot is not None else SIMPLE_SNAPSHOT
        self.title_text = title
        self.body_text = body_text
        self.viewport_size = {"width": 1280, "height": 720}
        self.keyboard = FakeKeyboard()
        self.mouse = FakeMouse()
        self.context = None
        self.closed = False
        self.events = []
        self.on_click = None
        self.response_status = 200
        self.screenshot_bytes = b"\xff\xd8\xff\xe0fakejpeg"
        self.locator_texts = {}
        self.locator_attrs = {}
        self.filled = []
        self.selected = []
        self.back_result = FakeResponse(200)
        self.forward_result = FakeResponse(200)

    def title(self):
        return self.title_text

    def aria_snapshot(self, **kwargs):
        self.events.append(("aria_snapshot", kwargs))
        return self.snapshot_raw(self) if callable(self.snapshot_raw) else self.snapshot_raw

    def locator(self, selector):
        return FakeLocator(self, selector)

    def evaluate(self, script):
        self.events.append(("evaluate", script))
        if "innerWidth" in script:
            return {"w": self.viewport_size["width"], "h": self.viewport_size["height"]}
        return None

    def goto(self, url, **kwargs):
        self.events.append(("goto", url, kwargs))
        self.url = url
        return FakeResponse(self.response_status)

    def go_back(self, **kwargs):
        self.events.append(("go_back", kwargs))
        if self.back_result is not None:
            self.url = "https://previous.example/"
        return self.back_result

    def go_forward(self, **kwargs):
        self.events.append(("go_forward", kwargs))
        if self.forward_result is not None:
            self.url = "https://forward.example/"
        return self.forward_result

    def reload(self, **kwargs):
        self.events.append(("reload", kwargs))
        return FakeResponse(200)

    def screenshot(self, **kwargs):
        self.events.append(("screenshot", kwargs))
        return self.screenshot_bytes

    def wait_for_load_state(self, *a, **k):
        self.events.append(("wait_for_load_state", a, k))

    def bring_to_front(self):
        self.events.append(("bring_to_front",))

    def close(self):
        self.closed = True
        if self.context is not None and self in self.context.pages:
            self.context.pages.remove(self)


class FakeContext:
    def __init__(self, pages=None):
        self.pages = list(pages or [])
        for page in self.pages:
            page.context = self
        self.timeouts = []

    def set_default_timeout(self, value):
        self.timeouts.append(("timeout", value))

    def set_default_navigation_timeout(self, value):
        self.timeouts.append(("navigation_timeout", value))

    def new_page(self):
        page = FakePage()
        page.context = self
        self.pages.append(page)
        return page


class FakeBrowser:
    def __init__(self, contexts=None):
        self.contexts = list(contexts or [])
        self.connected = True
        self.closed = False

    def is_connected(self):
        return self.connected

    def close(self):
        self.closed = True
        self.connected = False

    def new_context(self):
        context = FakeContext([])
        self.contexts.append(context)
        return context


class FakePlaywright:
    def __init__(self, results):
        self.results = list(results)
        self.endpoints = []
        self.stopped = False

    def start(self):
        return self

    def stop(self):
        self.stopped = True

    @property
    def chromium(self):
        return self

    def connect_over_cdp(self, endpoint, timeout=None):
        self.endpoints.append((endpoint, timeout))
        if not self.results:
            raise RuntimeError("no fake browser result")
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FakeProcess:
    def __init__(self):
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def make_controller(*, page=None, pages=None, guard=None):
    if pages is None:
        pages = [page] if page is not None else [FakePage()]
    page = page or pages[0]
    context = FakeContext(pages)
    page.context = context
    browser = FakeBrowser([context])
    controller = CB.CDPBrowser(guard=guard)
    controller._browser = browser
    controller._context = context
    controller._page = page
    return controller, page, context


# ── ARIA snapshot pruning and bounded refs ─────────────────────────
def test_prune_aria_snapshot_filters_viewport_strips_wrappers_and_collapses_links():
    raw = (
        '- generic [box=0,0,1280,720]:\n'
        '  - button "Submit" [ref=e12] [box=10,20,100,30]\n'
        '  - generic:\n'
        '    - button "Nested" [ref=e19] [box=10,40,100,20]\n'
        '  - generic [box=10,50,100,20]:\n'
        '    - textbox "Name" [ref=e13] [box=10,50,100,20]\n'
        '  - generic:\n'
        '    - link "Details" [ref=e14] [box=10,100,100,20]:\n'
        '      - /url: /details\n'
        '  - paragraph [box=10,150,300,60]:\n'
        '    - text: ' + ("A" * 260) + ' [ref=e15]\n'
        '  - button "Offscreen" [ref=e16] [box=10,-600,100,30]\n'
        '  - button "Margin" [ref=e17] [box=10,-120,100,30]\n'
        '  - button "Right" [ref=e18] [box=1500,20,100,30]\n'
        '  - generic:\n'
    )
    text = CB.prune_aria_snapshot(raw, viewport={"width": 1280, "height": 720})
    assert '- button "Submit" [e12]' in text
    assert '- button "Nested" [e19]' in text
    assert 'textbox "Name" [e13]' in text
    assert "Details [e14]" in text
    assert "/url" not in text
    assert "Offscreen" not in text and "Right" not in text
    assert '- button "Margin" [e17]' in text
    assert "… (+60 chars: get_text e15)" in text
    assert "A" * 201 not in text
    assert "generic" not in text

    index = CB.prune_aria_snapshot(raw, viewport={"width": 1280, "height": 720}, mode="index")
    assert '- button "Submit" [e12]' in index
    assert "Details [e14]" in index
    assert 'textbox "Name" [e13]' in index
    assert "AAAA" not in index


def test_prune_aria_snapshot_caps_at_7200_chars_and_extracts_refs():
    raw = "\n".join(f'- button "Button {i}" [ref=e{i}] [box=10,10,100,30]'
                    for i in range(1, 500))
    text = CB.prune_aria_snapshot(raw, viewport={"width": 1280, "height": 720})
    assert len(text) <= CB.MAX_SNAPSHOT_CHARS == 7200
    assert "snapshot truncated" in text
    refs = CB.refs_from_snapshot(text)
    assert refs
    assert all(name.startswith("e") for name in refs)
    assert CB.MAX_SNAPSHOT_CHARS == 7200


# ── persistent profile, launch flags and CDP connection ────────────
def test_profile_dir_and_launch_argv_are_loopback_and_gpu_light(monkeypatch, tmp_path):
    assert CB.profile_dir() == tmp_path / "xdg_data_home" / "starlight/browser-profile"
    override = tmp_path / "custom-profile"
    monkeypatch.setenv("STARLIGHT_BROWSER_PROFILE", str(override))
    assert CB.profile_dir() == override

    argv = CB.build_launch_argv("/usr/bin/chromium", tmp_path / "profile")
    assert argv[0] == "/usr/bin/chromium"
    assert f"--user-data-dir={tmp_path / 'profile'}" in argv
    assert "--remote-debugging-address=127.0.0.1" in argv
    assert "--remote-debugging-port=9222" in argv
    assert "--disable-gpu-compositing" in argv
    assert "--headless" not in argv
    assert CB.CDP_ENDPOINT == "http://127.0.0.1:9222"


def test_launch_starts_visible_chromium_with_profile(monkeypatch, tmp_path):
    seen = {}

    def fake_popen(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(CB.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(CB, "_browser_env", lambda: {"PATH": "/usr/bin"})
    controller = CB.CDPBrowser(profile=tmp_path / "profile")
    monkeypatch.setattr(controller, "cdp_reachable", lambda timeout=0.6: True)
    proc = controller.launch(executable="/usr/bin/chromium", wait_timeout=0.5)
    assert isinstance(proc, FakeProcess)
    assert seen["argv"][0] == "/usr/bin/chromium"
    assert f"--user-data-dir={tmp_path / 'profile'}" in seen["argv"]
    assert "--remote-debugging-address=127.0.0.1" in seen["argv"]
    assert seen["kwargs"]["start_new_session"] is True
    assert (tmp_path / "profile").is_dir()


def test_connect_uses_loopback_cdp_and_auto_launches_when_missing(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    browser = FakeBrowser([])
    fake_pw = FakePlaywright([ConnectionError("not running"), browser])
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: fake_pw)

    controller = CB.CDPBrowser()
    launches = []
    monkeypatch.setattr(controller, "launch", lambda **kwargs: launches.append(kwargs))
    connected = controller.connect()
    assert connected is browser
    assert launches == [{}]
    assert fake_pw.endpoints == [("http://127.0.0.1:9222", 4000),
                                 ("http://127.0.0.1:9222", 4000)]
    assert controller._page is not None

    # auto_launch=False reports the missing endpoint without launching.
    no_launch = CB.CDPBrowser()
    other_pw = FakePlaywright([ConnectionError("not running")])
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: other_pw)
    with pytest.raises(ValueError, match="not running"):
        no_launch.connect(auto_launch=False)


def test_close_detaches_without_killing_browser(monkeypatch):
    controller, page, context = make_controller()
    starter = SimpleNamespace(stopped=False)

    def stop():
        starter.stopped = True

    starter.stop = stop
    controller._pw = starter
    proc = FakeProcess()
    controller._process = proc
    result = controller.close()
    assert result["status"] == "completed" and result["verified"] is True
    assert result["detached"] is True
    assert controller._browser is None and controller._page is None
    assert starter.stopped is True
    assert proc.terminated is False and proc.killed is False


def test_cdp_reachable_and_status(monkeypatch, tmp_path):
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    controller = CB.CDPBrowser(profile=tmp_path / "profile")
    monkeypatch.setattr(CB.urllib.request, "urlopen", lambda *a, **k: Response())
    assert controller.cdp_reachable() is True
    monkeypatch.setattr(CB.urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    assert controller.cdp_reachable() is False
    status = CB.dispatch({"action": "status"}, browser=controller)
    assert status["status"] == "completed" and status["untrusted_content"] is False
    assert status["connected"] is False


# ── refs, stale refusal, DOM diff and navigation ───────────────────
def test_snapshot_click_diff_and_stale_ref_after_navigation():
    controller, page, context = make_controller()
    snap = controller.snapshot("a11y")
    assert snap["status"] == "completed" and snap["untrusted_content"] is True
    assert snap["action"] == "snapshot" and snap["ref_count"] >= 3
    assert len(snap["snapshot"]) <= 7200
    assert snap["url"] == "https://example.com/"

    clicked = controller.click("e12")
    assert clicked["status"] == "completed" and clicked["untrusted_content"] is True
    assert clicked["action"] == "click" and clicked["navigated"] is False
    assert clicked["changed"] is False and clicked["diff"] == "No visible DOM change."
    assert ("click", "aria-ref=e12") in page.events

    # Ref forms accepted: e14, [e14] and [ref=e14].
    for ref in ("e14", "[e14]", "[ref=e14]"):
        out = controller.click(ref)
        assert out["status"] == "completed"

    # Navigation clears refs; the old ref is refused with the exact message.
    def navigate(selector):
        page.url = "https://example.com/next"
        page.snapshot_raw = NEXT_SNAPSHOT

    page.on_click = navigate
    moved = controller.click("e12")
    assert moved["navigated"] is True
    assert "Next" in moved["snapshot"] or "Next" in moved["title"] or moved["url"].endswith("/next")
    assert moved["untrusted_content"] is True
    page.on_click = None

    with pytest.raises(CB.StaleRefError, match=r"Ref e12 is stale; run snapshot again"):
        controller.click("e12")
    stale = CB.dispatch({"action": "click", "ref": "e12"}, browser=controller)
    assert stale["status"] == "error" and stale["verified"] is False
    assert "Ref e12 is stale; run snapshot again" in stale["error"]

    # A fresh snapshot repopulates refs for the new URL.
    refreshed = controller.snapshot()
    assert "e20" in refreshed["snapshot"]
    assert controller.click("e20")["status"] == "completed"


def test_click_type_select_scroll_find_get_text_screenshot_and_tabs(monkeypatch):
    page1 = FakePage(url="https://example.com/", snapshot=SIMPLE_SNAPSHOT, title="One")
    page2 = FakePage(url="https://two.example/", snapshot=NEXT_SNAPSHOT, title="Two")
    controller, page, context = make_controller(pages=[page1, page2])

    controller.snapshot()
    typed = controller.type("e13", "hello world")
    assert typed["status"] == "completed" and typed["action"] == "type"
    assert typed["submitted"] is False and typed["untrusted_content"] is True
    assert ("fill", "aria-ref=e13", "hello world") in page.events

    submitted = controller.type("e13", "hello", submit=True)
    assert submitted["submitted"] is True
    assert any(event[0] == "press" and event[2] == "Enter" for event in page.events)

    controller.select("e13", "opt-1")
    controller.select("e13", label="Option One")
    assert page.selected == ["opt-1", "Option One"]
    with pytest.raises(ValueError, match="option value or label"):
        controller.select("e13")

    scrolled = controller.scroll("down")
    assert scrolled["status"] == "completed" and page.mouse.wheels == [(0, 600)]
    controller.scroll("up")
    controller.scroll("top")
    controller.scroll("bottom")
    by_ref = controller.scroll("down", ref="e12")
    assert "e12" in by_ref["result"]
    assert ("scroll_into_view", "aria-ref=e12") in page.events
    with pytest.raises(ValueError, match="direction"):
        controller.scroll("sideways")

    found = controller.find("submit")
    assert found["status"] == "completed" and found["count"] == 1 and found["untrusted_content"]
    assert "Submit" in found["matches"][0]
    with pytest.raises(ValueError):
        controller.find("")

    page.body_text = "".join(str(i % 10) for i in range(4500))
    first = controller.get_text(page=1)
    assert len(first["text"]) == 2000 and first["pages"] == 3 and first["has_more"] is True
    third = controller.get_text(page=3)
    assert len(third["text"]) == 500 and third["has_more"] is False
    with pytest.raises(ValueError, match="page"):
        controller.get_text(page=4)
    page.locator_texts["aria-ref=e12"] = "Button inner text"
    by_ref_text = controller.get_text("e12")
    assert by_ref_text["text"] == "Button inner text" and by_ref_text["ref"] == "e12"

    shot = controller.screenshot()
    assert shot["status"] == "completed" and shot["bytes"] > 0
    assert shot["mime"] == "image/jpeg" and shot["untrusted_content"] is True
    with_ref_shot = controller.screenshot(ref="e12")
    assert with_ref_shot["ref"] == "e12"
    import desktop.screen_vision as SV
    monkeypatch.setattr(SV, "describe_image_bytes", lambda prompt, data: "A form with fields.")
    described = controller.screenshot(prompt="What is shown?", ref="e12")
    assert described["description"] == "A form with fields."
    assert described["untrusted_content"] is True

    controller._page = page1
    tabs = controller.tabs()
    assert tabs["count"] == 2 and tabs["tabs"][0]["current"] is True
    assert tabs["untrusted_content"] is True
    switched = controller.tab(2)
    assert switched["index"] == 2 and controller._page is page2
    assert ("bring_to_front",) in page2.events
    with pytest.raises(ValueError):
        controller.tab(9)

    created = controller.new_tab("https://new.example/")
    assert created["action"] == "new_tab" and created["url"] == "https://new.example/"
    assert len(context.pages) == 3
    closed = controller.close_tab()
    assert closed["action"] == "close_tab" and closed["remaining"] == 2
    closed_numbered = controller.close_tab(1)
    assert closed_numbered["remaining"] == 1


def test_back_forward_reload_and_open(monkeypatch):
    page = FakePage(url="https://example.com/start", snapshot=SIMPLE_SNAPSHOT)
    controller, page, context = make_controller(page=page)
    page.on_click = lambda selector: setattr(page, "url", "https://example.com/start")
    moved = controller.back()
    assert moved["navigated"] is True and page.url == "https://previous.example/"
    forward = controller.forward()
    assert forward["navigated"] is True and page.url == "https://forward.example/"
    reloaded = controller.reload()
    assert reloaded["status"] == "completed" and reloaded["action"] == "reload"

    page.url = "https://example.com/start"
    page.back_result = None
    page.forward_result = None
    with pytest.raises(ValueError, match="No back history"):
        controller.back()
    with pytest.raises(ValueError, match="No forward history"):
        controller.forward()

    opened = controller.open("example.com/page")
    assert opened["status"] == "completed" and opened["verified"] is True
    assert opened["url"] == "https://example.com/page"
    assert opened["untrusted_content"] is True

    page.response_status = 404
    with pytest.raises(ValueError, match="HTTP 404"):
        controller.open("https://example.com/missing")
    with pytest.raises(ValueError):
        controller.open("javascript:alert(1)")


def test_snapshot_cap_and_cdp_action_verbs(monkeypatch):
    controller, page, context = make_controller()
    result = CB.dispatch({"action": "snapshot", "mode": "index"}, browser=controller)
    assert result["status"] == "completed" and result["mode"] == "index"
    assert result["untrusted_content"] is True and len(result["snapshot"]) <= 7200

    # CDP canonical aliases and the read-only status default.
    assert CB.canonical_verb("switch tabs") == "tab"
    assert CB.canonical_verb("get text") == "get_text"
    assert CB.canonical_verb("refresh") == "reload"
    with pytest.raises(ValueError):
        CB.canonical_verb("evaluate")
    status = CB.dispatch({"action": "status"}, browser=controller)
    assert status["untrusted_content"] is False
    assert CB.dispatch({"action": "snapshot"}, browser=controller)["action"] == "snapshot"
    assert controller.action("snapshot")["action"] == "snapshot"
    assert CB.dispatch("nope", browser=controller)["status"] == "error"


# ── password redaction and sensitive form confirmation ─────────────
def test_type_redacts_password_value_and_marks_receipt():
    def snapshot(p):
        secret = p.filled[-1] if p.filled else ""
        extra = f'\n- text: password value {secret}' if p.filled else ""
        return '- textbox "Password" [ref=e9] [box=10,10,100,30]' + extra

    page = FakePage(snapshot=snapshot)
    page.locator_attrs["aria-ref=e9"] = {"type": "password"}
    controller, page, context = make_controller(page=page)
    controller.snapshot()
    secret = "hunter2-super-secret"
    receipt = CB.dispatch({"action": "type", "ref": "e9", "text": secret}, browser=controller)
    assert receipt["status"] == "completed"
    assert receipt["password_redacted"] is True and receipt["redacted"] is True
    assert secret not in json.dumps(receipt)
    assert "[redacted]" in receipt["diff"]
    assert ("fill", "aria-ref=e9", secret) in page.events


def test_sensitive_form_requires_confirmation_and_guard_domains(tmp_path):
    page = FakePage(snapshot='- button "Pay now" [ref=e12] [box=10,10,100,30]\n')
    controller, page, context = make_controller(page=page)
    CB.dispatch({"action": "snapshot"}, browser=controller)
    blocked = CB.dispatch({"action": "click", "ref": "e12"}, browser=controller)
    assert blocked["status"] == "confirmation_required"
    assert blocked["confirmation_required"] is True and blocked["untrusted_content"] is True
    assert not any(event[0] == "click" for event in page.events)

    confirmed = CB.dispatch({"action": "click", "ref": "e12", "confirm": True},
                            browser=controller)
    assert confirmed["status"] == "completed"

    # Domain confirmation rule matches subdomains too.
    domain_page = FakePage(url="https://pay.bank.example/", snapshot=SIMPLE_SNAPSHOT)
    domain_controller, _, _ = make_controller(
        page=domain_page, guard={"allow": [], "block": [], "confirm": ["bank.example"]})
    domain_controller.snapshot()
    with pytest.raises(CB.ConfirmationRequiredError):
        domain_controller.click("e12")
    assert domain_controller.click("e12", confirm=True)["status"] == "completed"

    # A fresh page with sensitive keywords but no cached snapshot is detected.
    key_page = FakePage(snapshot='- button "Delete account" [ref=e12] [box=10,10,100,30]\n')
    key_controller, _, _ = make_controller(page=key_page)
    key_controller.snapshot()
    keyed = CB.dispatch({"action": "key", "key": "Enter"}, browser=key_controller)
    assert keyed["status"] == "confirmation_required"


def test_guard_file_variants_bounds_and_blocked_open(monkeypatch, tmp_path):
    guard_file = tmp_path / "browser_guard.json"
    monkeypatch.setenv("STARLIGHT_BROWSER_GUARD", str(guard_file))
    guard_file.write_text(json.dumps({
        "blocklist": ["evil.example", "https://ads.bad.example/x"],
        "allowlist": ["*.ok.example", "good.example"],
        "confirm_domains": ["bank.example"],
    }), encoding="utf-8")
    guard = CB.load_guard()
    assert guard["block"] == ["evil.example", "https://ads.bad.example/x"]
    assert guard["allow"] == ["*.ok.example", "good.example"]
    assert guard["confirm"] == ["bank.example"]
    with pytest.raises(PermissionError, match="Blocked by browser guard: evil.example"):
        CB.guard_url("https://evil.example/page", guard)
    with pytest.raises(PermissionError, match="not in the allow list"):
        CB.guard_url("https://other.example/page", guard)
    assert CB.guard_url("https://sub.ok.example/x", guard) == "https://sub.ok.example/x"

    guard_file.write_text("{not valid json", encoding="utf-8")
    assert CB.load_guard() == {"allow": [], "block": [], "confirm": []}
    guard_file.write_text(json.dumps({
        "allow": ["good.example", 2, "  "], "block": "evil.example",
        "sensitive": ["bank.example"]}), encoding="utf-8")
    parsed = CB.load_guard()
    assert parsed["allow"] == ["good.example"] and parsed["block"] == ["evil.example"]
    assert parsed["confirm"] == ["bank.example"]

    # Blocked navigation never calls goto.
    page = FakePage()
    controller, page, context = make_controller(page=page)
    controller.guard = guard
    result = CB.dispatch({"action": "open", "url": "https://evil.example/x"},
                         browser=controller)
    assert result["status"] == "error" and result["verified"] is False
    assert "Blocked by browser guard" in result["error"]
    assert not any(event[0] == "goto" for event in page.events)
    assert CB.domain_of("https://Sub.Example.COM/path") == "sub.example.com"


# ── loopback-only endpoint validation ──────────────────────────────
@pytest.mark.parametrize("endpoint", [
    "http://127.0.0.1:9222",
    "http://127.0.0.1:9222/",
    "  http://127.0.0.1:9222  ",
])
def test_validate_endpoint_accepts_canonical_loopback(endpoint):
    assert CB.validate_endpoint(endpoint) == "http://127.0.0.1:9222"


@pytest.mark.parametrize("endpoint", [
    "", "   ", None, 9222,
    "http://localhost:9222",
    "http://127.0.0.2:9222",
    "http://192.168.1.10:9222",
    "http://example.com:9222",
    "https://127.0.0.1:9222",
    "ws://127.0.0.1:9222",
    "http://127.0.0.1:9223",
    "http://127.0.0.1",
    "http://user:pass@127.0.0.1:9222",
    "http://user@127.0.0.1:9222",
    "http://127.0.0.1:9222/json/version",
    "http://127.0.0.1:9222/?a=1",
    "http://127.0.0.1:9222/#frag",
    "http://127.0.0.1:notaport",
])
def test_validate_endpoint_rejects_remote_credentialed_or_alternate_targets(endpoint):
    with pytest.raises(ValueError, match="loopback HTTP endpoint"):
        CB.validate_endpoint(endpoint)


def test_controller_rejects_non_loopback_endpoint_and_rechecks_before_network(monkeypatch):
    with pytest.raises(ValueError, match="loopback HTTP endpoint"):
        CB.CDPBrowser(endpoint="http://192.168.1.10:9222")
    with pytest.raises(ValueError, match="loopback HTTP endpoint"):
        CB.CDPBrowser(endpoint="https://127.0.0.1:9222")

    controller = CB.CDPBrowser(profile=Path("/tmp/never-used-profile"))
    controller.endpoint = "http://10.0.0.5:9222"
    opened = []
    monkeypatch.setattr(CB.urllib.request, "urlopen",
                        lambda *a, **k: opened.append((a, k)))
    assert controller.cdp_reachable() is False
    assert opened == []

    called = []
    sync_api = pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: called.append("playwright"))
    with pytest.raises(ValueError, match="loopback HTTP endpoint"):
        controller.connect(auto_launch=False)
    assert called == []
    assert controller._browser is None
