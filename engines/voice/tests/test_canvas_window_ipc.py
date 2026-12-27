"""Headless tests for Canvas window geometry, IPC, lock, mocked GTK shell and HTTP."""
from __future__ import annotations

import copy
import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import uuid

import pytest

from canvas import renderer as R
from canvas import server as S
from canvas import window as W


# ── helpers ───────────────────────────────────────────────────────
def short_socket_path():
    base = Path("/tmp/opencode")
    if not base.is_dir():
        base = Path("/tmp")
    return str(base / f"starlight-canvas-test-{uuid.uuid4().hex[:12]}.sock")


class RecorderLayerShell:
    calls = []

    class Edge:
        TOP = "top"
        BOTTOM = "bottom"
        LEFT = "left"
        RIGHT = "right"

    class KeyboardMode:
        ON_DEMAND = "ON_DEMAND"
        NONE = "NONE"

    class Layer:
        OVERLAY = "OVERLAY"
        TOP = "TOP"

    @classmethod
    def init_for_window(cls, window):
        cls.calls.append(("init_for_window", window))

    @classmethod
    def set_namespace(cls, window, namespace):
        cls.calls.append(("set_namespace", window, namespace))

    @classmethod
    def set_layer(cls, window, layer):
        cls.calls.append(("set_layer", window, layer))

    @classmethod
    def set_keyboard_mode(cls, window, mode):
        cls.calls.append(("set_keyboard_mode", window, mode))

    @classmethod
    def set_anchor(cls, window, edge, anchored):
        cls.calls.append(("set_anchor", window, edge, anchored))

    @classmethod
    def set_margin(cls, window, edge, value):
        cls.calls.append(("set_margin", window, edge, value))


class FakeSettings:
    def __init__(self):
        self.calls = []

    def set_enable_javascript(self, value):
        self.calls.append(("javascript", value))

    def set_hardware_acceleration_policy(self, value):
        self.calls.append(("hardware_acceleration", value))

    def set_enable_webgl(self, value):
        self.calls.append(("webgl", value))

    def set_enable_media_stream(self, value):
        self.calls.append(("media_stream", value))

    def set_enable_developer_extras(self, value):
        self.calls.append(("developer_extras", value))


class FakeWidget:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.visible = False
        self.presented = 0
        self.destroyed = False
        self.signals = {}
        self.default_size = None
        self.title = kwargs.get("title")
        self.decorated = None
        self._parent = None

    def set_decorated(self, value):
        self.decorated = value

    def set_title(self, value):
        self.title = value

    def set_default_size(self, width, height):
        self.default_size = (width, height)

    def set_visible(self, value):
        self.visible = bool(value)

    def set_child(self, widget):
        self.child = widget
        widget._parent = self

    def show(self):
        self.visible = True

    def hide(self):
        self.visible = False

    def present(self):
        self.presented += 1

    def destroy(self):
        self.destroyed = True

    def connect(self, name, callback):
        self.signals[name] = callback


class FakeBox(FakeWidget):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.children = []

    def set_child(self, widget):
        self.children = [widget]
        widget._parent = self

    def append(self, widget):
        if widget._parent is not None and hasattr(widget._parent, "remove"):
            widget._parent.remove(widget)
        self.children.append(widget)
        widget._parent = self

    def remove(self, widget):
        if widget in self.children:
            self.children.remove(widget)
        if widget._parent is self:
            widget._parent = None


class FakeWebView(FakeWidget):
    instances = []

    def __init__(self):
        super().__init__()
        self.settings = FakeSettings()
        self.loaded_uris = []
        FakeWebView.instances.append(self)

    def get_settings(self):
        return self.settings

    def load_uri(self, uri):
        self.loaded_uris.append(uri)

    def get_parent(self):
        return self._parent


class FakeGtk:
    class Orientation:
        VERTICAL = "vertical"

    Window = FakeWidget
    Box = FakeBox


class FakeApp(FakeWidget):
    def __init__(self, application=None):
        super().__init__()
        self.application = application
        self.hold_calls = 0
        self.release_calls = 0
        self.quit_calls = 0

    def hold(self):
        self.hold_calls += 1

    def release(self):
        self.release_calls += 1

    def quit(self):
        self.quit_calls += 1


class FakeApplicationWindow(FakeWidget):
    def __init__(self, application=None, **kwargs):
        super().__init__(**kwargs)
        self.application = application


def fake_toolkit():
    FakeWebView.instances = []
    RecorderLayerShell.calls = []
    app = FakeApp()

    class Gtk:
        Orientation = SimpleNamespace(VERTICAL="vertical")
        Window = FakeWidget
        ApplicationWindow = FakeApplicationWindow
        Box = FakeBox

    WebKit = SimpleNamespace(
        WebView=FakeWebView,
        HardwareAccelerationPolicy=SimpleNamespace(NEVER="NEVER"),
    )
    return {
        "Gtk": Gtk, "WebKit": WebKit, "LayerShell": RecorderLayerShell,
        "Gio": SimpleNamespace(ApplicationFlags=SimpleNamespace(NON_UNIQUE="non-unique")),
        "GLib": SimpleNamespace(idle_add=lambda fn: None),
        "app": app,
    }


def send_raw_socket(path, payload, timeout=2.0):
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(payload)
        chunks = []
        while b"\n" not in b"".join(chunks):
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks).split(b"\n", 1)[0].decode("utf-8")
    finally:
        sock.close()


# ── environment / preload order ───────────────────────────────────
def test_window_module_sets_mandatory_cpu_environment_before_gi_and_preloads_layer_shell():
    expected = {
        "WEBKIT_DMABUF_RENDERER_FORCE_SHM": "1",
        "WEBKIT_DISABLE_DMABUF_RENDERER": "0",
        "WEBKIT_DISABLE_COMPOSITING_MODE": "1",
        "GSK_RENDERER": "cairo",
        "__NV_DISABLE_EXPLICIT_SYNC": "1",
    }
    assert W.MANDATORY_ENV == expected
    for key, value in expected.items():
        assert os.environ[key] == value
    assert W.APPLICATION_ID == "starlight-canvas"

    source = Path(W.__file__).read_text(encoding="utf-8")
    env_pos = source.index("MANDATORY_ENV")
    cdll_pos = source.index('ctypes.CDLL("libgtk4-layer-shell.so")')
    gi_pos = source.index("import gi", cdll_pos)
    repo_pos = source.index("from gi.repository", gi_pos)
    assert env_pos < cdll_pos < gi_pos < repo_pos
    assert '"WEBKIT_DISABLE_DMABUF_RENDERER": "1"' not in source


def test_preload_and_environment_happen_before_gi_import_in_fresh_process(tmp_path):
    record = tmp_path / "order.txt"
    fake_gi_dir = tmp_path / "fake_modules"
    fake_gi_dir.mkdir()
    (fake_gi_dir / "gi.py").write_text(
        "import os\n"
        f"with open({str(record)!r}, 'a', encoding='utf-8') as fh:\n"
        "    fh.write('gi:' + os.environ.get('WEBKIT_DMABUF_RENDERER_FORCE_SHM', '') "
        "+ ':' + os.environ.get('WEBKIT_DISABLE_DMABUF_RENDERER', '') "
        "+ ':' + os.environ.get('GSK_RENDERER', '') + '\\n')\n",
        encoding="utf-8",
    )
    script = (
        "import ctypes\n"
        f"record = {str(record)!r}\n"
        "class Dummy:\n"
        "    pass\n"
        "def fake_cdll(name):\n"
        "    with open(record, 'a', encoding='utf-8') as fh:\n"
        "        fh.write('cdll:' + name + '\\n')\n"
        "    return Dummy()\n"
        "ctypes.CDLL = fake_cdll\n"
        "import canvas.window\n"
    )
    env = dict(os.environ)
    voice_dir = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = os.pathsep.join([str(fake_gi_dir), voice_dir])
    result = subprocess.run([sys.executable, "-c", script], env=env,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    lines = record.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "cdll:libgtk4-layer-shell.so"
    assert lines[1] == "gi:1:0:cairo"


def test_configure_environment_reasserts_values(monkeypatch):
    for key in W.MANDATORY_ENV:
        monkeypatch.setenv(key, "wrong")
    W.configure_environment()
    for key, value in W.MANDATORY_ENV.items():
        assert os.environ[key] == value


# ── geometry / CLI / controller ───────────────────────────────────
def test_dock_geometry_and_keyboard_modes():
    assert set(W.DOCK_PRESETS) == set(S.DOCKS) == {
        "right", "bottom_right", "top_right", "center", "fullscreen"}
    right = W.dock_geometry("right")
    assert right["width"] == 480 and right["height"] is None
    assert right["edges"] == ["top", "right", "bottom"]
    assert right["margins"] == {"top": 12, "right": 12, "bottom": 12}
    bottom = W.dock_geometry("bottom_right")
    assert (bottom["width"], bottom["height"]) == (540, 420)
    assert bottom["edges"] == ["bottom", "right"]
    top = W.dock_geometry("top_right")
    assert (top["width"], top["height"]) == (540, 420)
    assert top["edges"] == ["top", "right"]
    center = W.dock_geometry("center")
    assert (center["width"], center["height"]) == (960, 680)
    assert center["edges"] == []
    full = W.dock_geometry("fullscreen")
    assert full["width"] is None and full["height"] is None
    assert set(full["edges"]) == {"top", "bottom", "left", "right"}
    assert W.dock_geometry("right", monitor_width=300, monitor_height=200)["width"] == 308
    assert W.dock_geometry("right", monitor_width=400, monitor_height=200)["width"] == 388
    with pytest.raises(ValueError):
        W.dock_geometry("left")

    assert W.keyboard_mode_name("on_demand") == "ON_DEMAND"
    assert W.keyboard_mode_name("none") == "NONE"
    with pytest.raises(ValueError):
        W.keyboard_mode_name("always")


def test_commands_from_argv_maps_flags_to_ipc():
    assert W.commands_from_argv([]) == [{"cmd": "show"}]
    assert W.commands_from_argv(["--show"]) == [{"cmd": "show"}]
    assert W.commands_from_argv(["--hide"]) == [{"cmd": "hide"}]
    assert W.commands_from_argv([
        "--show", "--mode", "detached", "--dock", "bottom_right",
        "--keyboard", "none", "--toast", "Build done",
    ]) == [
        {"cmd": "mode", "mode": "detached"},
        {"cmd": "dock", "dock": "bottom_right"},
        {"cmd": "keyboard", "mode": "none"},
        {"cmd": "toast", "message": "Build done"},
        {"cmd": "show"},
    ]
    assert W.commands_from_argv(["--mode=attached", "--dock=center"]) == [
        {"cmd": "mode", "mode": "attached"},
        {"cmd": "dock", "dock": "center"},
    ]
    assert W.commands_from_argv(["--click-through", "--status", "--quit"]) == [
        {"cmd": "click_through"}, {"cmd": "status"}, {"cmd": "quit"}]
    assert W.commands_from_argv(["--help"]) == [{"cmd": "help"}]
    assert W.commands_from_argv(["--version"]) == [{"cmd": "version"}]
    with pytest.raises(ValueError):
        W.commands_from_argv(["--dock"])
    with pytest.raises(ValueError):
        W.commands_from_argv(["--unknown"])


def test_window_controller_state_machine_and_toast_sanitization():
    calls = []

    class Backend:
        def __getattr__(self, name):
            def method(*args):
                calls.append((name, args))
            return method

    controller = W.WindowController(Backend())
    assert controller.state() == {
        "visible": False, "mode": "attached", "dock": "right",
        "keyboard": "on_demand", "click_through": False, "title": "Starlight Canvas",
    }
    shown = controller.handle({"cmd": "show"})
    assert shown["ok"] and shown["verified"] and controller.visible is True
    assert ("show", ("attached", "right")) in calls

    detached = controller.handle({"cmd": "mode", "mode": "detached"})
    assert detached["data"]["mode"] == "detached"
    assert ("set_mode", ("detached",)) in calls
    attached = controller.handle({"cmd": "attach"})
    assert attached["data"]["mode"] == "attached"
    with pytest.raises(Exception) if False else pytest.raises(ValueError):
        # Invalid mode is reported as an error reply, not raised.
        raise ValueError("placeholder")
    invalid = controller.handle({"cmd": "mode", "mode": "floating"})
    assert invalid["ok"] is False and invalid["status"] == "error"

    docked = controller.handle({"cmd": "dock", "dock": "center"})
    assert docked["data"]["dock"] == "center"
    assert ("set_dock", ("center",)) in calls
    assert controller.handle({"cmd": "dock", "dock": "left"})["ok"] is False

    click = controller.handle({"cmd": "click_through"})
    assert click["ok"] and controller.keyboard == "none" and controller.click_through is True
    assert ("set_keyboard_mode", ("none",)) in calls
    again = controller.handle({"cmd": "click_through"})
    assert again["ok"] and controller.keyboard == "on_demand" and controller.click_through is False
    assert ("set_keyboard_mode", ("on_demand",)) in calls

    toast = controller.handle({"cmd": "toast", "message": "\x1b[31mHeads up\x1b[0m\tnow", "level": "warn"})
    assert toast["ok"] and toast["message"] == "Heads up now"
    assert ("toast", ("Heads up now", "warn")) in calls
    assert controller.handle({"cmd": "toast", "message": ""})["ok"] is False
    assert controller.handle({"cmd": "toast", "message": "x" * 500})["message"].endswith("…")
    assert len(controller.handle({"cmd": "toast", "message": "y" * 500})["message"]) == 300
    assert controller.handle({"cmd": "status"})["ok"] is True
    assert controller.handle({"cmd": "help"})["message"].startswith("Canvas flags:")
    assert controller.handle({"cmd": "version"})["message"] == "starlight-canvas 1.0"
    assert controller.handle({"cmd": "quit"})["ok"]
    assert ("quit", ()) in calls
    assert controller.handle({"cmd": "nonsense"})["ok"] is False
    assert controller.handle({"cmd": None})["ok"] is False

    with pytest.raises(ValueError):
        W.WindowController(mode="bad")
    with pytest.raises(ValueError):
        W.WindowController(dock="bad")
    with pytest.raises(ValueError):
        W.WindowController(keyboard="bad")


# ── IPC socket / instance lock ────────────────────────────────────
def test_window_ipc_server_roundtrip_limits_and_cleanup():
    path = short_socket_path()
    controller = W.WindowController()
    ipc = W.WindowIPCServer(path, handler=controller.handle).start()
    try:
        reply = S.send_ipc({"cmd": "dock", "dock": "top_right"}, path=path)
        assert reply["ok"] is True and reply["data"]["dock"] == "top_right"
        assert S.window_alive(path) is True

        bad_json = json.loads(send_raw_socket(path, b"{not json}\n"))
        assert bad_json["ok"] is False and "Invalid Canvas command" in bad_json["error"]
        non_object = json.loads(send_raw_socket(path, b"[]\n"))
        assert non_object["ok"] is False
        oversized = json.loads(send_raw_socket(path, (b"{" + b"x" * 70000 + b"}\n")))
        assert oversized["ok"] is False and "too large" in oversized["error"]
        empty = json.loads(send_raw_socket(path, b"\n"))
        assert empty["ok"] is False
        invalid_reply = json.loads(send_raw_socket(
            path, json.dumps({"cmd": "dock", "dock": "left"}).encode() + b"\n"))
        assert invalid_reply["ok"] is False

        with pytest.raises(RuntimeError):
            W.WindowIPCServer(path, handler=controller.handle).start()
    finally:
        ipc.stop()
    assert not Path(path).exists()

    # A stale non-listening pathname is unlinked before binding.
    stale = short_socket_path()
    Path(stale).write_text("stale", encoding="utf-8")
    replacement = W.WindowIPCServer(stale, handler=controller.handle).start()
    try:
        assert S.window_alive(stale) is True
    finally:
        replacement.stop()


def test_instance_lock_is_exclusive_and_released():
    path = Path(short_socket_path() + ".lock")
    first = W.InstanceLock(path)
    second = W.InstanceLock(path)
    try:
        assert first.acquire() is True
        assert second.acquire() is False
        first.release()
        assert second.acquire() is True
        second.release()
    finally:
        first.release()
        second.release()
        try:
            path.unlink()
        except FileNotFoundError:
            pass


# ── mocked GTK shell ──────────────────────────────────────────────
def test_gtk_backend_uses_single_webview_and_reparents_without_reload():
    toolkit = fake_toolkit()
    controller = W.WindowController()
    backend = W._GtkBackend(toolkit, controller, url="http://127.0.0.1:8760/canvas")
    controller.backend = backend
    try:
        assert len(FakeWebView.instances) == 1
        webview = FakeWebView.instances[0]
        assert webview.loaded_uris == ["http://127.0.0.1:8760/canvas"]
        settings_calls = dict(webview.settings.calls)
        assert settings_calls["javascript"] is True
        assert settings_calls["hardware_acceleration"] == "NEVER"
        assert settings_calls["webgl"] is False
        assert settings_calls["media_stream"] is False
        assert settings_calls["developer_extras"] is False

        assert ("init_for_window", backend.overlay) in RecorderLayerShell.calls
        assert ("set_namespace", backend.overlay, "starlight-canvas") in RecorderLayerShell.calls
        assert ("set_layer", backend.overlay, "OVERLAY") in RecorderLayerShell.calls
        assert ("set_keyboard_mode", backend.overlay, "ON_DEMAND") in RecorderLayerShell.calls
        assert backend.overlay.visible is False
        assert webview.get_parent() is backend.overlay_box
        assert toolkit["app"].hold_calls == 1

        controller.handle({"cmd": "show"})
        assert backend.overlay.visible is True
        assert backend.detached.visible is False
        assert backend.overlay.presented == 1

        controller.handle({"cmd": "mode", "mode": "detached"})
        assert backend.overlay.visible is False
        assert backend.detached.visible is True
        assert webview.get_parent() is backend.detached_box
        assert len(FakeWebView.instances) == 1
        assert webview.loaded_uris == ["http://127.0.0.1:8760/canvas"]

        controller.handle({"cmd": "attach"})
        assert webview.get_parent() is backend.overlay_box
        assert backend.overlay.visible is True and backend.detached.visible is False
        assert len(FakeWebView.instances) == 1

        RecorderLayerShell.calls.clear()
        controller.handle({"cmd": "dock", "dock": "bottom_right"})
        assert ("set_anchor", backend.overlay, "bottom", True) in RecorderLayerShell.calls
        assert ("set_anchor", backend.overlay, "right", True) in RecorderLayerShell.calls
        assert ("set_margin", backend.overlay, "bottom", 16) in RecorderLayerShell.calls
        assert backend.overlay.default_size == (540, 420)

        controller.handle({"cmd": "dock", "dock": "fullscreen"})
        assert ("set_anchor", backend.overlay, "top", True) in RecorderLayerShell.calls
        assert ("set_anchor", backend.overlay, "left", True) in RecorderLayerShell.calls

        controller.handle({"cmd": "keyboard", "mode": "none"})
        assert ("set_keyboard_mode", backend.overlay, "NONE") in RecorderLayerShell.calls
        controller.handle({"cmd": "click_through"})
        assert ("set_keyboard_mode", backend.overlay, "ON_DEMAND") in RecorderLayerShell.calls

        controller.handle({"cmd": "hide"})
        assert backend.overlay.visible is False and backend.detached.visible is False

        close_handler = backend.detached.signals["close-request"]
        assert close_handler(backend.detached) is True
        assert controller.visible is False
    finally:
        controller.handle({"cmd": "quit"})
    assert backend.detached.destroyed and backend.overlay.destroyed
    assert toolkit["app"].release_calls == 1 and toolkit["app"].quit_calls == 1


def test_toolkit_status_reports_missing_packages_without_installing():
    info = W.toolkit_status()
    assert set(info) >= {"available", "missing", "errors", "packages", "webkit_version"}
    assert isinstance(info["missing"], list) and isinstance(info["packages"], list)
    assert W.missing_packages([
        "libgtk4-layer-shell.so", "WebKit 6.0 typelib", "PyGObject (gi)",
    ]) == ["gtk4-layer-shell", "webkitgtk-6.0", "python-gobject"]


def test_run_help_version_status_and_missing_stack(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("STARLIGHT_CANVAS_RUNTIME_DIR", str(tmp_path / "runtime"))
    assert W.run(["--help"]) == 0
    assert "--mode attached|detached" in capsys.readouterr().out
    assert W.run(["--version"]) == 0
    assert "starlight-canvas 1.0" in capsys.readouterr().out
    assert W.run(["--status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["ok"] is True and status["data"]["running"] is False
    assert W.run(["--bogus"]) == 2
    assert "Unknown Canvas window argument" in capsys.readouterr().err

    monkeypatch.setattr(W, "toolkit_status", lambda: {
        "available": False,
        "missing": ["libgtk4-layer-shell.so", "WebKit 6.0 typelib"],
        "errors": ["missing"],
        "packages": ["gtk4-layer-shell", "webkitgtk-6.0"],
        "webkit_version": None,
    })
    assert W.run(["--show"]) == 2
    err = capsys.readouterr().err
    assert "native GTK4/WebKitGTK/layer-shell stack unavailable" in err
    assert "Install Arch package(s): gtk4-layer-shell, webkitgtk-6.0" in err


# ── server events + auto-spawn controls ───────────────────────────
def test_canvas_server_state_events_and_command_matrix(monkeypatch, tmp_path):
    monkeypatch.setenv("STARLIGHT_CANVAS_NO_SPAWN", "1")
    monkeypatch.setenv("STARLIGHT_CANVAS_REPORTS_DIR", str(tmp_path / "reports"))
    server = S.CanvasServer(auto_spawn=False)
    channel = server.hub.subscribe()
    try:
        receipt = server.render({
            "kind": "markdown", "title": "Event Report", "content": "# Hi",
            "dock": "bottom_right", "mode": "detached",
        })
        assert receipt["status"] == "completed" and receipt["verified"] is True
        assert receipt["data"]["title"] == "Event Report"
        assert receipt["data"]["state"]["mode"] == "detached"
        assert receipt["data"]["state"]["dock"] == "bottom_right"
        assert receipt["data"]["state"]["visible"] is True
        event = channel.get_nowait()
        assert event["type"] == "load_document"
        assert event["document"]["title"] == "Event Report"
        assert server.snapshot()["current"]["title"] == "Event Report"

        assert server.command("dock", dock="center")["data"]["dock"] == "center"
        assert channel.get_nowait()["type"] == "set_dock"
        assert server.command("attach")["data"]["mode"] == "attached"
        assert channel.get_nowait()["type"] == "set_mode"
        assert server.command("keyboard", mode="none")["data"]["click_through"] is True
        assert server.command("click_through")["data"]["keyboard"] == "on_demand"
        assert server.command("hide")["data"]["visible"] is False
        assert channel.get_nowait()["type"] == "hide"
        assert server.command("show")["data"]["visible"] is True
        assert channel.get_nowait()["type"] == "show"
        toast = server.command("toast", message="Saved\x1b[0m")
        assert toast["message"] == "Saved"
        assert channel.get_nowait()["type"] == "toast"
        assert server.command("status")["data"]["visible"] is True
        history = server.history()
        assert len(history["data"]["reports"]) == 1
        name = history["data"]["reports"][0]["name"]
        reopened = server.command("open_history", name=name)
        assert reopened["status"] == "completed" and reopened["data"]["title"] == "Event Report"
        assert channel.get_nowait()["type"] == "load_document"
        with pytest.raises(S.CanvasError):
            server.command("bogus")
        with pytest.raises(S.CanvasError):
            server.render({"kind": "markdown", "content": "x", "dock": "left"})
        with pytest.raises(S.CanvasError):
            server.render({"kind": "markdown", "content": "x", "mode": "bad"})
    finally:
        server.hub.unsubscribe(channel)


def test_ensure_window_spawn_controls(monkeypatch, tmp_path):
    spawned = []

    class FakeProc:
        pid = 12345

    monkeypatch.setattr(S, "window_alive", lambda *a, **k: False)
    monkeypatch.setattr(S.subprocess, "Popen",
                        lambda argv, **kwargs: spawned.append((argv, kwargs)) or FakeProc())

    monkeypatch.setenv("STARLIGHT_CANVAS_NO_SPAWN", "1")
    assert S.ensure_window() is False
    assert spawned == []

    monkeypatch.setenv("STARLIGHT_CANVAS_NO_SPAWN", "0")
    monkeypatch.setenv("STARLIGHT_CANVAS_AUTOSPAWN", "0")
    assert S.ensure_window() is False
    assert spawned == []

    monkeypatch.setenv("STARLIGHT_CANVAS_AUTOSPAWN", "1")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("STARLIGHT_CANVAS_FORCE_SPAWN", raising=False)
    assert S.ensure_window() is False
    assert spawned == []

    monkeypatch.setenv("STARLIGHT_CANVAS_FORCE_SPAWN", "1")
    monkeypatch.setenv("STARLIGHT_CANVAS_LAUNCHER", str(tmp_path / "launcher"))
    assert S.ensure_window(mode="detached", dock="bottom_right") is True
    assert len(spawned) == 1
    argv, kwargs = spawned[0]
    assert argv == [str(tmp_path / "launcher"), "--show", "--mode", "detached",
                    "--dock", "bottom_right"]
    assert kwargs["start_new_session"] is True
    assert kwargs["close_fds"] is True
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL

    monkeypatch.setattr(S, "window_alive", lambda *a, **k: True)
    assert S.ensure_window() is True
    assert len(spawned) == 1


# ── HTTP loopback integration + SSE ───────────────────────────────
@pytest.fixture
def canvas_http_api(monkeypatch, tmp_path):
    for key in ("XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setenv("STARLIGHT_CANVAS_NO_SPAWN", "1")
    monkeypatch.setenv("STARLIGHT_CANVAS_REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("STARLIGHT_CANVAS_ALLOWED_ROOTS", str(tmp_path / "roots"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "runtime"))
    (tmp_path / "roots").mkdir()
    (tmp_path / "runtime").mkdir()
    source = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("_canvas_http_test_main", source)
    engine = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, engine)
    spec.loader.exec_module(engine)
    monkeypatch.setattr(engine, "CONFIG", copy.deepcopy(engine.CONFIG))
    monkeypatch.setattr(engine, "PIPELINE", SimpleNamespace(
        running=True, last_wake_persona="moonlight", listen_all=False,
        vad_gate=SimpleNamespace(_backend_name="synthetic"),
        heartbeat=SimpleNamespace(enabled=False), verifier=SimpleNamespace(enabled=False)))
    monkeypatch.setattr(engine, "_asr_config_block", lambda: {})
    monkeypatch.setattr(engine, "_llm_config_block", lambda: {})
    monkeypatch.setattr(engine, "_get_llm_mode_safe", lambda: "local")
    monkeypatch.setattr(engine, "_asr_live_on", lambda: False)
    monkeypatch.setattr(engine, "_asr_stream_flags",
                      lambda: {"vad_gate": True, "smart_endpoint": False})
    from brain import activity, provider, self_control
    from desktop import observer
    import voice_loop
    monkeypatch.setattr(activity, "snapshot", lambda: {"active": [], "recent": []})
    monkeypatch.setattr(provider, "status", lambda **kwargs: {})
    monkeypatch.setattr(self_control, "snapshot", lambda: {"sleeping": False})
    monkeypatch.setattr(observer, "snapshot", lambda: {})
    source_loop = voice_loop
    monkeypatch.setattr(source_loop, "FAST_REPLY_ENABLED", source_loop.FAST_REPLY_ENABLED)
    S.reset_canvas()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), engine.DebugHandler)
    worker = threading.Thread(target=httpd.serve_forever,
                              kwargs={"poll_interval": 0.01}, daemon=True)
    worker.start()

    def request(method, path, *, body=None, raw=None, headers=None):
        request_headers = dict(headers or {})
        if body is not None and raw is None:
            raw = json.dumps(body).encode()
            request_headers.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=5)
        try:
            connection.request(method, path, body=raw, headers=request_headers)
            response = connection.getresponse()
            payload = response.read()
            try:
                parsed = json.loads(payload) if payload else None
            except ValueError:
                parsed = payload
            return response.status, dict(response.headers), parsed
        finally:
            connection.close()

    api = SimpleNamespace(request=request, port=httpd.server_port, engine=engine,
                          tmp_path=tmp_path, server=httpd)
    try:
        yield api
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join(timeout=2)
        S.reset_canvas()


def read_sse_event(connection, response, timeout=5.0):
    deadline = time.time() + timeout
    event_name = None
    data_lines = []
    while time.time() < deadline:
        line = response.fp.readline()
        if not line:
            break
        decoded = line.decode("utf-8", errors="replace").rstrip("\r\n")
        if decoded.startswith("event:"):
            event_name = decoded.split(":", 1)[1].strip()
        elif decoded.startswith("data:"):
            data_lines.append(decoded.split(":", 1)[1].lstrip())
        elif decoded == "" and data_lines:
            return event_name, json.loads("\n".join(data_lines))
    raise AssertionError("SSE stream ended before an event arrived")


def test_http_canvas_shell_render_document_history_window_and_security(canvas_http_api):
    api = canvas_http_api
    status, headers, body = api.request("GET", "/canvas")
    assert status == 200
    assert headers["Content-Type"].startswith("text/html")
    assert headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert b"Starlight Canvas" in body and b"/canvas/events" in body

    status, _, payload = api.request("GET", "/canvas/state")
    assert status == 200 and payload["status"] == "completed"
    assert payload["data"]["visible"] is False
    assert payload["data"]["mode"] == "attached" and payload["data"]["dock"] == "right"

    status, _, rendered = api.request("POST", "/canvas/render", body={
        "kind": "markdown", "title": "HTTP Report", "content": "# Hello\n\nBody",
    })
    assert status == 200 and rendered["status"] == "completed" and rendered["verified"] is True
    data = rendered["data"]
    assert data["title"] == "HTTP Report"
    assert data["doc_url"].startswith("/canvas/doc/")
    report_name = data["report_name"]
    assert report_name.endswith("_http-report.html")
    assert (api.tmp_path / "reports" / report_name).is_file()

    status, headers, page = api.request("GET", data["doc_url"])
    assert status == 200
    assert headers["Content-Security-Policy"] == R.CSP_BASE
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert b"<h1>Hello</h1>" in page and b"HTTP Report" in page

    status, _, history = api.request("GET", "/canvas/history")
    assert status == 200
    assert [item["name"] for item in history["data"]["reports"]] == [report_name]
    status, headers, saved = api.request("GET", "/canvas/history/" + report_name)
    assert status == 200 and headers["Content-Security-Policy"] == R.CSP_BASE
    assert b"HTTP Report" in saved
    status, _, missing = api.request("GET", "/canvas/history/20990101_000000_missing.html")
    assert status == 404 and missing["status"] == "error"
    status, _, traversal = api.request("GET", "/canvas/history/..%2Fsecret.html")
    assert status == 404 and traversal["status"] == "error"
    status, _, missing_doc = api.request("GET", "/canvas/doc/not-a-valid-id")
    assert status == 404 and missing_doc["status"] == "error"
    status, _, unknown = api.request("GET", "/canvas/nope")
    assert status == 404

    status, _, docked = api.request("POST", "/canvas/window", body={
        "action": "dock", "dock": "bottom_right"})
    assert status == 200 and docked["data"]["dock"] == "bottom_right"
    status, _, detached = api.request("POST", "/canvas/window", body={"action": "detach"})
    assert status == 200 and detached["data"]["mode"] == "detached"
    status, _, hidden = api.request("POST", "/canvas/window", body={"action": "hide"})
    assert status == 200 and hidden["data"]["visible"] is False
    status, _, shown = api.request("POST", "/canvas/window", body={"action": "show"})
    assert status == 200 and shown["data"]["visible"] is True
    status, _, invalid = api.request("POST", "/canvas/window", body={"action": "bogus"})
    assert status == 400 and invalid["status"] == "error"
    status, _, missing_action = api.request("POST", "/canvas/window", body={})
    assert status == 400 and missing_action["status"] == "error"

    status, _, bad_kind = api.request("POST", "/canvas/render", body={"kind": "video"})
    assert status == 400 and bad_kind["status"] == "error"
    status, _, wrong_type = api.request(
        "POST", "/canvas/render", raw=b"{}", headers={"Content-Type": "text/plain"})
    assert status == 415
    before = len(list((api.tmp_path / "reports").glob("*.html")))
    status, _, oversized = api.request(
        "POST", "/canvas/render",
        raw=b'{"kind":"text","content":"' + b"x" * (1024 * 1024 + 10) + b'"}',
        headers={"Content-Type": "application/json"})
    assert status == 413
    assert len(list((api.tmp_path / "reports").glob("*.html"))) == before

    # Loopback protections and local-origin CORS.
    status, _, denied = api.request("GET", "/canvas", headers={"Host": "evil.example"})
    assert status == 403
    status, _, denied = api.request("GET", "/canvas",
                                   headers={"Origin": "http://evil.example"})
    assert status == 403
    status, _, denied = api.request("POST", "/canvas/render", body={
        "kind": "markdown", "content": "should not render"},
        headers={"Origin": "http://evil.example"})
    assert status == 403
    assert len(list((api.tmp_path / "reports").glob("*.html"))) == before
    status, headers, allowed = api.request(
        "GET", "/canvas/state", headers={"Origin": "http://127.0.0.1:3000"})
    assert status == 200 and headers["Access-Control-Allow-Origin"] == "http://127.0.0.1:3000"
    status, headers, _ = api.request(
        "OPTIONS", "/canvas/render", headers={
            "Origin": "http://127.0.0.1:8760",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        })
    assert status == 204 and headers["Access-Control-Allow-Methods"] == "POST"
    status, headers, _ = api.request(
        "OPTIONS", "/canvas/doc/abc123", headers={
            "Origin": "http://127.0.0.1:8760",
            "Access-Control-Request-Method": "GET",
        })
    assert status == 204 and headers["Access-Control-Allow-Methods"] == "GET"


def test_http_canvas_sse_streams_state_load_document_and_dock(canvas_http_api):
    api = canvas_http_api
    connection = http.client.HTTPConnection("127.0.0.1", api.port, timeout=5)
    try:
        connection.request("GET", "/canvas/events")
        response = connection.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type") == "text/event-stream"
        assert response.getheader("Cache-Control") == "no-store"
        assert response.getheader("Connection") == "close"

        name, data = read_sse_event(connection, response)
        assert name == "state"
        assert data["type"] == "state"
        assert data["state"]["mode"] == "attached"
        assert "current" in data

        status, _, rendered = api.request("POST", "/canvas/render", body={
            "kind": "markdown", "title": "SSE Doc", "content": "# Live"})
        assert status == 200
        deadline = time.time() + 5
        found = None
        while time.time() < deadline:
            event_name, event_data = read_sse_event(connection, response)
            if event_name == "load_document":
                found = event_data
                break
        assert found is not None
        assert found["document"]["title"] == "SSE Doc"
        assert found["document"]["doc_url"] == rendered["data"]["doc_url"]

        status, _, _ = api.request("POST", "/canvas/window", body={
            "action": "dock", "dock": "center"})
        assert status == 200
        dock_event = None
        deadline = time.time() + 5
        while time.time() < deadline:
            event_name, event_data = read_sse_event(connection, response)
            if event_name == "set_dock":
                dock_event = event_data
                break
        assert dock_event is not None and dock_event["dock"] == "center"
    finally:
        connection.close()
        # Unblock the server's SSE wait queue and let it notice the closed socket.
        S.get_canvas().hub.publish({"type": "toast", "message": "test cleanup"})
