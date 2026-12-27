"""Native CPU-only Wayland/Hyprland window shell for Starlight Canvas.

Requires GTK4, PyGObject, WebKitGTK 6.0 (WebKitGTK 2.52+) and
gtk4-layer-shell.  The window is deliberately a thin shell: all document
rendering and state live in the loopback voice service (127.0.0.1:8760).

Two GTK window shells exist at once: a layer-shell overlay (attached) and a
normal ``Gtk.ApplicationWindow`` (detached).  One ``WebKit.WebView`` is
reparented between them so switching modes never reloads the page.
"""
from __future__ import annotations

import os

# ---------------------------------------------------------------------------
# Mandatory environment for WebKitGTK 2.52+ CPU/SHM rendering (zero VRAM).
# These are set before GTK/WebKit are imported, and WEBKIT_DISABLE_DMABUF_RENDERER
# is always "0" (never "1").
# ---------------------------------------------------------------------------
MANDATORY_ENV = {
    "WEBKIT_DMABUF_RENDERER_FORCE_SHM": "1",
    "WEBKIT_DISABLE_DMABUF_RENDERER": "0",
    "WEBKIT_DISABLE_COMPOSITING_MODE": "1",
    "GSK_RENDERER": "cairo",
    "__NV_DISABLE_EXPLICIT_SYNC": "1",
}
for _key, _value in MANDATORY_ENV.items():
    os.environ[_key] = _value


def configure_environment():
    """Re-assert the mandatory CPU/SHM WebKit/GTK environment."""
    for key, value in MANDATORY_ENV.items():
        os.environ[key] = value


# Mandatory load order: the layer-shell shared library must be preloaded with
# ctypes *before* importing gi/GTK/WebKit.
import ctypes  # noqa: E402

_LAYER_SHELL_LIB = None
_LAYER_SHELL_LIB_ERROR = None
try:
    _LAYER_SHELL_LIB = ctypes.CDLL("libgtk4-layer-shell.so")
except OSError as _exc:  # package missing on this host; reported at launch
    _LAYER_SHELL_LIB_ERROR = str(_exc)

# Only after the preload attempt may PyGObject be imported.
try:  # noqa: E402
    import gi  # type: ignore
    _GI_IMPORT_ERROR = None
except Exception as _exc:  # type: ignore
    gi = None
    _GI_IMPORT_ERROR = str(_exc)

from datetime import datetime
import fcntl
import json
from pathlib import Path
import signal
import socket
import sys
import threading
import time

from canvas.server import (
    DOCKS,
    KEYBOARD_MODES,
    MODES,
    _clean_text,
    lock_path,
    runtime_dir,
    send_ipc,
    socket_path,
)

APPLICATION_ID = "starlight-canvas"
DEFAULT_URL = "http://127.0.0.1:8760/canvas"
MAX_IPC_LINE = 65536

ARCH_PACKAGES = {
    "gtk4-layer-shell": "gtk4-layer-shell",
    "webkitgtk-6.0": "webkitgtk-6.0",
    "WebKit 6.0": "webkitgtk-6.0",
    "Gtk4LayerShell": "gtk4-layer-shell",
    "PyGObject": "python-gobject",
    "gi": "python-gobject",
}

DOCK_PRESETS = {
    "right": {
        "width": 480, "height": None,
        "edges": ("top", "right", "bottom"),
        "margins": {"top": 12, "right": 12, "bottom": 12},
    },
    "bottom_right": {
        "width": 540, "height": 420,
        "edges": ("bottom", "right"),
        "margins": {"bottom": 16, "right": 16},
    },
    "top_right": {
        "width": 540, "height": 420,
        "edges": ("top", "right"),
        "margins": {"top": 16, "right": 16},
    },
    "center": {
        "width": 960, "height": 680,
        "edges": (),
        "margins": {},
    },
    "fullscreen": {
        "width": None, "height": None,
        "edges": ("top", "bottom", "left", "right"),
        "margins": {},
    },
}


class CanvasWindowUnavailable(RuntimeError):
    """Missing native GTK4/WebKitGTK/layer-shell dependency."""

    def __init__(self, message, missing=None):
        super().__init__(message)
        self.missing = list(missing or [])


def missing_packages(missing):
    packages = []
    for item in missing or []:
        for key, package in ARCH_PACKAGES.items():
            if key.lower() in str(item).lower() and package not in packages:
                packages.append(package)
    return packages


def toolkit_status():
    """Inspect native toolkit availability without creating any window."""
    missing = []
    errors = []
    toolkit = {"available": False, "missing": missing, "errors": errors,
               "packages": [], "webkit_version": None}
    if _LAYER_SHELL_LIB is None:
        missing.append("libgtk4-layer-shell.so")
        errors.append(f"libgtk4-layer-shell.so: {_LAYER_SHELL_LIB_ERROR}")
    if gi is None:
        missing.append("PyGObject (gi)")
        errors.append(f"gi: {_GI_IMPORT_ERROR}")
        toolkit["packages"] = missing_packages(missing)
        return toolkit
    try:
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk, Gio, GLib  # noqa: F401
    except Exception as exc:
        missing.append(f"Gtk 4.0 typelib ({type(exc).__name__}: {exc})")
        errors.append(f"Gtk 4.0: {exc}")
    try:
        gi.require_version("WebKit", "6.0")
        from gi.repository import WebKit  # noqa: F401
        try:
            major = int(WebKit.get_major_version()) if hasattr(WebKit, "get_major_version") else None
            minor = int(WebKit.get_minor_version()) if hasattr(WebKit, "get_minor_version") else None
            if major is not None and minor is not None:
                toolkit["webkit_version"] = f"{major}.{minor}"
                if (major, minor) < (2, 52):
                    missing.append(f"WebKitGTK >= 2.52 (found {major}.{minor})")
                    errors.append(f"WebKitGTK {major}.{minor} is older than required 2.52")
        except Exception:
            pass
    except Exception as exc:
        missing.append(f"WebKit 6.0 typelib ({type(exc).__name__}: {exc})")
        errors.append(f"WebKit 6.0: {exc}")
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell  # noqa: F401
    except Exception as exc:
        missing.append(f"Gtk4LayerShell 1.0 typelib ({type(exc).__name__}: {exc})")
        errors.append(f"Gtk4LayerShell 1.0: {exc}")
    toolkit["available"] = not missing
    toolkit["packages"] = missing_packages(missing)
    return toolkit


def _load_toolkit():
    info = toolkit_status()
    if not info["available"]:
        packages = info["packages"]
        hint = (" Install Arch package(s): " + ", ".join(packages) + ".") if packages else ""
        raise CanvasWindowUnavailable(
            "Starlight Canvas needs GTK4 + WebKitGTK 2.52+ + gtk4-layer-shell "
            "(Python PyGObject). Missing: " + "; ".join(info["missing"]) + "." + hint,
            missing=info["missing"],
        )
    from gi.repository import Gtk, Gio, GLib, WebKit, Gtk4LayerShell
    return {
        "Gtk": Gtk, "Gio": Gio, "GLib": GLib, "WebKit": WebKit,
        "LayerShell": Gtk4LayerShell,
    }


# ── Pure geometry / command logic (testable headless) ─────────────
def dock_geometry(dock, monitor_width=1920, monitor_height=1080):
    """Resolve a dock preset to pixel size, layer-shell edges and margins."""
    if dock not in DOCK_PRESETS:
        raise ValueError(f"Unknown dock preset: {dock!r}")
    preset = DOCK_PRESETS[dock]
    mw = max(320, int(monitor_width or 1920))
    mh = max(240, int(monitor_height or 1080))
    width = preset["width"]
    height = preset["height"]
    margins = dict(preset["margins"])
    if width is not None:
        width = max(200, min(int(width), mw - margins.get("left", 0) - margins.get("right", 0)))
    if height is not None:
        height = max(160, min(int(height), mh - margins.get("top", 0) - margins.get("bottom", 0)))
    return {
        "dock": dock,
        "width": width,
        "height": height,
        "edges": list(preset["edges"]),
        "margins": margins,
    }


def keyboard_mode_name(mode):
    if mode == "on_demand":
        return "ON_DEMAND"
    if mode == "none":
        return "NONE"
    raise ValueError(f"Unknown keyboard mode: {mode!r}")


def commands_from_argv(argv=None):
    """Translate thin CLI flags into Canvas window IPC command dicts."""
    args = list(sys.argv[1:] if argv is None else argv)
    commands = []
    show = False
    hide = False
    index = 0
    setters = []
    while index < len(args):
        token = args[index]
        if token in ("--show", "show"):
            show = True
        elif token in ("--hide", "hide"):
            hide = True
        elif token in ("--status", "status"):
            commands.append({"cmd": "status"})
        elif token in ("--quit", "quit"):
            commands.append({"cmd": "quit"})
        elif token in ("--toggle-click-through", "--click-through", "click-through"):
            commands.append({"cmd": "click_through"})
        elif token in ("--mode", "--set-mode", "--dock", "--set-dock", "--keyboard", "--toast"):
            if index + 1 >= len(args):
                raise ValueError(f"{token} requires a value.")
            value = args[index + 1]
            index += 1
            if token in ("--mode", "--set-mode"):
                setters.append({"cmd": "mode", "mode": value})
            elif token in ("--dock", "--set-dock"):
                setters.append({"cmd": "dock", "dock": value})
            elif token == "--keyboard":
                setters.append({"cmd": "keyboard", "mode": value})
            else:
                commands.append({"cmd": "toast", "message": value})
        elif token.startswith("--mode="):
            setters.append({"cmd": "mode", "mode": token.split("=", 1)[1]})
        elif token.startswith("--set-mode="):
            setters.append({"cmd": "mode", "mode": token.split("=", 1)[1]})
        elif token.startswith("--dock="):
            setters.append({"cmd": "dock", "dock": token.split("=", 1)[1]})
        elif token.startswith("--set-dock="):
            setters.append({"cmd": "dock", "dock": token.split("=", 1)[1]})
        elif token.startswith("--keyboard="):
            setters.append({"cmd": "keyboard", "mode": token.split("=", 1)[1]})
        elif token.startswith("--toast="):
            commands.append({"cmd": "toast", "message": token.split("=", 1)[1]})
        elif token in ("--help", "-h"):
            commands.append({"cmd": "help"})
        elif token in ("--version",):
            commands.append({"cmd": "version"})
        else:
            raise ValueError(f"Unknown Canvas window argument: {token}")
        index += 1
    ordered = setters + commands
    if hide:
        ordered.append({"cmd": "hide"})
    if show or not ordered:
        ordered.append({"cmd": "show"})
    return ordered


class WindowController:
    """State machine for the native window shell; shared by GTK and IPC tests."""

    def __init__(self, backend=None, *, mode="attached", dock="right",
                 visible=False, keyboard="on_demand"):
        if mode not in MODES:
            raise ValueError(f"Unknown mode: {mode!r}")
        if dock not in DOCKS:
            raise ValueError(f"Unknown dock: {dock!r}")
        if keyboard not in KEYBOARD_MODES:
            raise ValueError(f"Unknown keyboard mode: {keyboard!r}")
        self.backend = backend
        self.mode = mode
        self.dock = dock
        self.visible = bool(visible)
        self.keyboard = keyboard

    @property
    def click_through(self):
        return self.keyboard == "none"

    def state(self):
        return {
            "visible": self.visible,
            "mode": self.mode,
            "dock": self.dock,
            "keyboard": self.keyboard,
            "click_through": self.click_through,
            "title": "Starlight Canvas",
        }

    def _call(self, name, *args):
        if self.backend is None:
            return
        method = getattr(self.backend, name, None)
        if callable(method):
            method(*args)

    def _reply(self, message=None):
        return {
            "ok": True,
            "status": "ok",
            "verified": True,
            "data": self.state(),
            "message": message or "Canvas window state updated.",
        }

    def _error(self, message):
        return {"ok": False, "status": "error", "verified": False,
                "error": message, "data": self.state()}

    def handle(self, command):
        if not isinstance(command, dict) or not isinstance(command.get("cmd"), str):
            return self._error("Expected a JSON command object with a string 'cmd'.")
        cmd = command.get("cmd").strip().lower()
        try:
            if cmd == "show":
                self.visible = True
                self._call("show", self.mode, self.dock)
                return self._reply("Canvas window shown.")
            if cmd == "hide":
                self.visible = False
                self._call("hide")
                return self._reply("Canvas window hidden.")
            if cmd in ("mode", "set_mode", "attach", "detach"):
                mode = "attached" if cmd == "attach" else "detached" if cmd == "detach" else command.get("mode")
                if mode not in MODES:
                    return self._error("mode must be attached or detached.")
                self.mode = mode
                self._call("set_mode", mode)
                return self._reply(f"Canvas mode set to {mode}.")
            if cmd in ("dock", "set_dock"):
                dock = command.get("dock") or command.get("name")
                if dock not in DOCKS:
                    return self._error("dock must be right, bottom_right, top_right, center or fullscreen.")
                self.dock = dock
                self._call("set_dock", dock)
                return self._reply(f"Canvas dock set to {dock}.")
            if cmd in ("keyboard", "set_keyboard"):
                mode = command.get("keyboard") or command.get("mode")
                if mode not in KEYBOARD_MODES:
                    return self._error("keyboard must be on_demand or none.")
                self.keyboard = mode
                self._call("set_keyboard_mode", mode)
                return self._reply(f"Canvas keyboard mode set to {mode}.")
            if cmd in ("click_through", "toggle_click_through"):
                self.keyboard = "on_demand" if self.keyboard == "none" else "none"
                self._call("set_keyboard_mode", self.keyboard)
                return self._reply(
                    "Canvas click-through enabled." if self.keyboard == "none"
                    else "Canvas click-through disabled.")
            if cmd == "toast":
                message = _clean_text(command.get("message") or command.get("text") or "")
                if not message:
                    return self._error("toast requires a message.")
                level = command.get("level") or "info"
                if level not in ("info", "ok", "warn", "error"):
                    level = "info"
                self._call("toast", message, level)
                return self._reply(message)
            if cmd == "status":
                return self._reply("Canvas window status.")
            if cmd == "quit":
                self._call("quit")
                return self._reply("Canvas window quitting.")
            if cmd == "help":
                return self._reply(
                    "Canvas flags: --show --hide --mode attached|detached "
                    "--dock right|bottom_right|top_right|center|fullscreen "
                    "--keyboard on_demand|none --click-through --toast TEXT --status --quit")
            if cmd == "version":
                return self._reply("starlight-canvas 1.0")
        except Exception as exc:  # keep IPC responsive even if GTK errors
            return self._error(f"{type(exc).__name__}: {exc}")
        return self._error(f"Unknown Canvas command: {cmd or '(empty)'}.")


class InstanceLock:
    """Single-instance advisory lock (fcntl.flock on a user-owned file)."""

    def __init__(self, path=None):
        self.path = Path(path or lock_path())
        self.fd = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        try:
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        self.fd = fd
        return True

    def release(self):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None

    def __enter__(self):
        acquired = self.acquire()
        return self if acquired else None

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False


class WindowIPCServer:
    """Newline-delimited JSON Unix socket server for low-latency controls."""

    def __init__(self, path=None, handler=None, *, max_line=MAX_IPC_LINE):
        self.path = str(path or socket_path())
        self.handler = handler or (lambda command: {"ok": False, "error": "No handler"})
        self.max_line = int(max_line)
        self._socket = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()

    @staticmethod
    def _process_alive(path):
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.15)
            probe.connect(path)
            return True
        except OSError:
            return False
        finally:
            try:
                probe.close()
            except OSError:
                pass

    def start(self):
        with self._lock:
            if self._socket is not None:
                return self
            path = Path(self.path)
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                path.parent.chmod(0o700)
            except OSError:
                pass
            if path.exists():
                if self._process_alive(str(path)):
                    raise RuntimeError("Another Starlight Canvas window is already listening.")
                try:
                    path.unlink()
                except OSError:
                    pass
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(path))
            try:
                os.chmod(str(path), 0o600)
            except OSError:
                pass
            server.listen(8)
            server.settimeout(0.2)
            self._socket = server
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._serve, name="starlight-canvas-ipc", daemon=True)
            self._thread.start()
        return self

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._socket.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._handle_client(conn)
            except Exception:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _handle_client(self, conn):
        conn.settimeout(0.5)
        buffer = b""
        while b"\n" not in buffer and len(buffer) <= self.max_line:
            try:
                chunk = conn.recv(4096)
            except OSError:
                return
            if not chunk:
                break
            buffer += chunk
        line = buffer.split(b"\n", 1)[0].strip()
        if not line:
            reply = {"ok": False, "status": "error", "error": "Empty Canvas command."}
        elif len(line) > self.max_line:
            reply = {"ok": False, "status": "error", "error": "Canvas command too large."}
        else:
            try:
                command = json.loads(line.decode("utf-8"))
                if not isinstance(command, dict):
                    raise ValueError("Expected object")
                reply = self.handler(command)
                if not isinstance(reply, dict):
                    reply = {"ok": True, "status": "ok", "verified": True, "data": {}}
            except (UnicodeError, ValueError, TypeError) as exc:
                reply = {"ok": False, "status": "error", "error": f"Invalid Canvas command: {exc}"}
            except Exception as exc:
                reply = {"ok": False, "status": "error", "error": f"{type(exc).__name__}: {exc}"}
        payload = (json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            conn.sendall(payload)
        except OSError:
            pass

    def stop(self):
        with self._lock:
            self._stop.set()
            sock = self._socket
            self._socket = None
            thread = self._thread
            self._thread = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        try:
            if Path(self.path).exists() and not self._process_alive(self.path):
                Path(self.path).unlink()
        except OSError:
            pass

    def __enter__(self):
        return self.start()

    def __exit__(self, exc_type, exc, tb):
        self.stop()
        return False


# ── GTK shell (lazy imports below this line) ──────────────────────
class _GtkBackend:
    """Owns the two window shells and reparents the single WebView."""

    def __init__(self, toolkit, controller, url=DEFAULT_URL):
        self.tk = toolkit
        self.controller = controller
        self.url = url
        self.Gtk = toolkit["Gtk"]
        self.LayerShell = toolkit["LayerShell"]
        self.webview = None
        self._build()

    def _build(self):
        Gtk = self.Gtk
        WebKit = self.tk["WebKit"]
        app = self.tk["app"]
        self.overlay = Gtk.Window(title="Starlight Canvas Overlay")
        self.overlay.set_decorated(False)
        self.overlay_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.overlay.set_child(self.overlay_box)
        LayerShell = self.LayerShell
        LayerShell.init_for_window(self.overlay)
        try:
            LayerShell.set_namespace(self.overlay, "starlight-canvas")
        except Exception:
            pass
        try:
            LayerShell.set_layer(self.overlay, LayerShell.Layer.OVERLAY)
        except Exception:
            try:
                LayerShell.set_layer(self.overlay, LayerShell.Layer.TOP)
            except Exception:
                pass
        try:
            LayerShell.set_keyboard_mode(self.overlay, LayerShell.KeyboardMode.ON_DEMAND)
        except Exception:
            pass

        self.detached = Gtk.ApplicationWindow(application=app)
        self.detached.set_title("Starlight Canvas")
        self.detached.set_default_size(1024, 720)
        self.detached_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.detached.set_child(self.detached_box)
        self.detached.connect("close-request", self._on_detached_close)

        self.webview = WebKit.WebView()
        self._configure_webview(self.webview)
        self.webview.load_uri(self.url)
        self.overlay_box.append(self.webview)
        self._active_parent = self.overlay_box
        self._apply_dock(self.controller.dock)
        self._apply_keyboard(self.controller.keyboard)
        # Keep the application alive while both windows are hidden.
        try:
            app.hold()
        except Exception:
            pass

    def _configure_webview(self, webview):
        # Force CPU/SHM compositing; the environment is already set at import.
        try:
            settings = webview.get_settings()
            try:
                settings.set_enable_javascript(True)
            except Exception:
                pass
            try:
                settings.set_hardware_acceleration_policy(
                    self.tk["WebKit"].HardwareAccelerationPolicy.NEVER)
            except Exception:
                pass
            try:
                settings.set_enable_webgl(False)
            except Exception:
                pass
            try:
                settings.set_enable_media_stream(False)
            except Exception:
                pass
            try:
                settings.set_enable_developer_extras(False)
            except Exception:
                pass
        except Exception:
            pass

    def _on_detached_close(self, _window):
        self.controller.handle({"cmd": "hide"})
        return True  # keep the hidden WebView alive for instant toggling

    def _reparent(self, target_box):
        if target_box is self._active_parent:
            return
        parent = self.webview.get_parent()
        if parent is not None:
            if hasattr(parent, "remove"):
                parent.remove(self.webview)
            else:  # pragma: no cover - GTK4 Box always has remove
                parent.set_child(None)
        target_box.append(self.webview)
        self._active_parent = target_box

    def _clear_anchors(self):
        LayerShell = self.LayerShell
        for edge_name in ("top", "bottom", "left", "right"):
            edge = getattr(LayerShell.Edge, edge_name.upper())
            try:
                LayerShell.set_anchor(self.overlay, edge, False)
            except Exception:
                pass
            try:
                LayerShell.set_margin(self.overlay, edge, 0)
            except Exception:
                pass

    def _apply_dock(self, dock):
        geometry = dock_geometry(dock)
        LayerShell = self.LayerShell
        self._clear_anchors()
        margin_edges = {
            "top": LayerShell.Edge.TOP,
            "bottom": LayerShell.Edge.BOTTOM,
            "left": LayerShell.Edge.LEFT,
            "right": LayerShell.Edge.RIGHT,
        }
        # For fullscreen, leave the surface sized by all four anchors.
        for name in geometry["edges"]:
            try:
                LayerShell.set_anchor(self.overlay, margin_edges[name], True)
            except Exception:
                pass
        for name, value in geometry["margins"].items():
            try:
                LayerShell.set_margin(self.overlay, margin_edges[name], int(value))
            except Exception:
                pass
        width = geometry["width"] or 1
        height = geometry["height"] or 1
        try:
            self.overlay.set_default_size(int(width), int(height))
        except Exception:
            pass

    def _apply_keyboard(self, mode):
        LayerShell = self.LayerShell
        try:
            target = (LayerShell.KeyboardMode.NONE if mode == "none"
                      else LayerShell.KeyboardMode.ON_DEMAND)
            LayerShell.set_keyboard_mode(self.overlay, target)
        except Exception:
            pass

    @staticmethod
    def _set_visible(window, visible):
        # GTK4 replaced gtk_widget_show/hide with set_visible; keep fallbacks
        # for lightweight test doubles.
        try:
            window.set_visible(bool(visible))
        except Exception:
            try:
                (window.show if visible else window.hide)()
            except Exception:
                pass

    def _present_attached(self):
        self._reparent(self.overlay_box)
        self._apply_dock(self.controller.dock)
        self._apply_keyboard(self.controller.keyboard)
        self._set_visible(self.detached, False)
        self._set_visible(self.overlay, True)
        try:
            self.overlay.present()
        except Exception:
            pass

    def _present_detached(self):
        self._reparent(self.detached_box)
        self._set_visible(self.overlay, False)
        self._set_visible(self.detached, True)
        try:
            self.detached.present()
        except Exception:
            pass

    # backend protocol used by WindowController
    def show(self, mode, dock):
        if mode == "detached":
            self._present_detached()
        else:
            self._present_attached()

    def hide(self):
        for window in (self.overlay, self.detached):
            self._set_visible(window, False)

    def set_mode(self, mode):
        if not self.controller.visible:
            return
        if mode == "detached":
            self._present_detached()
        else:
            self._present_attached()

    def set_dock(self, dock):
        self._apply_dock(dock)

    def set_keyboard_mode(self, mode):
        self._apply_keyboard(mode)

    def toast(self, message, level="info"):
        # The shell page renders toasts from the SSE stream.
        return None

    def quit(self):
        try:
            self.detached.destroy()
        except Exception:
            pass
        try:
            self.overlay.destroy()
        except Exception:
            pass
        app = self.tk.get("app")
        if app is not None:
            try:
                app.release()
            except Exception:
                pass
            try:
                app.quit()
            except Exception:
                pass


def _forward_commands(commands, path=None, timeout=1.0):
    replies = []
    for command in commands:
        reply = send_ipc(command, path=path or socket_path(), timeout=timeout)
        if reply is None:
            return None
        replies.append(reply)
    return replies


def run(argv=None, *, url=None, sockets=False):
    """Entry point for ``bin/starlight-canvas``. Returns a process exit code."""
    configure_environment()
    try:
        commands = commands_from_argv(argv)
    except ValueError as exc:
        print(f"starlight-canvas: {exc}", file=sys.stderr)
        return 2
    sock_path = socket_path()
    lock = InstanceLock()
    if not lock.acquire():
        replies = _forward_commands(commands, path=sock_path)
        if replies is None:
            print("starlight-canvas: an instance holds the lock but is not answering.", file=sys.stderr)
            return 1
        if any(command.get("cmd") == "help" for command in commands):
            print(replies[-1].get("message", ""))
            return 0
        for reply in replies:
            if not reply.get("ok"):
                print(f"starlight-canvas: {reply.get('error', 'command failed')}", file=sys.stderr)
                return 1
        print(json.dumps(replies[-1], ensure_ascii=False))
        return 0
    ipc = None
    try:
        if any(command.get("cmd") == "help" for command in commands):
            controller = WindowController()
            print(controller.handle({"cmd": "help"})["message"])
            return 0
        if any(command.get("cmd") == "version" for command in commands):
            print("starlight-canvas 1.0")
            return 0
        if any(command.get("cmd") == "status" for command in commands):
            # No running instance owns the lock, so no socket is live.
            print(json.dumps({"ok": True, "status": "ok", "data": {
                "visible": False, "mode": "attached", "dock": "right",
                "keyboard": "on_demand", "click_through": False,
                "running": False}}))
            return 0
        info = toolkit_status()
        if not info["available"]:
            packages = info["packages"]
            hint = ("\nInstall Arch package(s): " + ", ".join(packages)) if packages else ""
            print(
                "starlight-canvas: native GTK4/WebKitGTK/layer-shell stack unavailable.\n"
                "Missing: " + "; ".join(info["missing"]) + hint,
                file=sys.stderr,
            )
            return 2

        toolkits = _load_toolkit()
        Gtk = toolkits["Gtk"]
        Gio = toolkits["Gio"]
        GLib = toolkits["GLib"]
        target_url = url or os.environ.get("STARLIGHT_CANVAS_URL", DEFAULT_URL)
        main_thread = threading.current_thread().ident
        state = {"backend": None, "controller": None, "app": None}

        def run_on_main(fn):
            if threading.current_thread().ident == main_thread:
                return fn()
            done = threading.Event()
            box = {}

            def invoke():
                try:
                    box["value"] = fn()
                except Exception as exc:
                    box["error"] = exc
                finally:
                    done.set()
                return False

            GLib.idle_add(invoke)
            if not done.wait(2.0):
                return {"ok": False, "status": "error", "error": "GTK main loop did not respond."}
            if "error" in box:
                return {"ok": False, "status": "error", "error": str(box["error"])}
            return box.get("value")

        app = Gtk.Application(application_id=APPLICATION_ID,
                              flags=Gio.ApplicationFlags.NON_UNIQUE)
        toolkits["app"] = app
        state["app"] = app

        def handle_ipc(command):
            controller = state.get("controller")
            if controller is None:
                return {"ok": False, "status": "error", "error": "Canvas window is not ready."}
            return run_on_main(lambda: controller.handle(command))

        def on_activate(_app):
            controller = WindowController()
            backend = _GtkBackend(toolkits, controller, url=target_url)
            controller.backend = backend
            state["controller"] = controller
            state["backend"] = backend
            for command in commands:
                if command.get("cmd") in ("help", "version"):
                    continue
                controller.handle(command)
            if not controller.visible:
                backend.hide()
            nonlocal ipc
            try:
                ipc = WindowIPCServer(sock_path, handler=handle_ipc).start()
            except Exception as exc:
                print(f"starlight-canvas: IPC unavailable: {exc}", file=sys.stderr)

        app.connect("activate", on_activate)
        try:
            return int(app.run([]))
        finally:
            if ipc is not None:
                ipc.stop()
    except CanvasWindowUnavailable as exc:
        print(f"starlight-canvas: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(run())
