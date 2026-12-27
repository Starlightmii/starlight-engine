"""Loopback state, event hub, IPC and shell UI for Starlight Canvas.

This module is standard-library only so the GTK/WebKit window process (which
runs under the system ``/usr/bin/python3``) can import the socket helpers even
when the project venv packages (markdown, pygments, ...) are unavailable.
Rendering itself is imported lazily from :mod:`canvas.renderer`.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import subprocess
import threading
import time

DOCKS = ("right", "bottom_right", "top_right", "center", "fullscreen")
MODES = ("attached", "detached")
KEYBOARD_MODES = ("on_demand", "none")
MAX_DOCUMENTS = 50
MAX_EVENTS = 64
MAX_TOAST_CHARS = 300
_ROOT = Path(__file__).resolve().parents[3]
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
_DOC_ID = re.compile(r"^(?:[a-f0-9]{16}|h-[a-f0-9]{12})$")


class CanvasError(ValueError):
    """Invalid Canvas command or request."""


# ── Unix socket helpers ───────────────────────────────────────────
def runtime_dir():
    override = os.environ.get("STARLIGHT_CANVAS_RUNTIME_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg and Path(xdg).is_absolute():
        return Path(xdg)
    return Path("/tmp")


def socket_path():
    override = os.environ.get("STARLIGHT_CANVAS_SOCKET", "").strip()
    if override:
        return override
    base = runtime_dir()
    uid = os.getuid()
    primary = base / "starlight-canvas.sock"
    # Unix domain socket paths are limited to ~107 bytes on Linux.
    if len(str(primary).encode("utf-8")) <= 100:
        return str(primary)
    return f"/tmp/starlight-canvas-{uid}.sock"


def lock_path():
    override = os.environ.get("STARLIGHT_CANVAS_LOCK", "").strip()
    if override:
        return override
    return str(runtime_dir() / "starlight-canvas.lock")


def send_ipc(command, *, path=None, timeout=0.05):
    """Send one newline-delimited JSON command to the canvas window.

    Returns the decoded reply dict, or ``None`` when the window is not
    listening (or did not reply within the short control budget).
    """
    if not isinstance(command, dict) or not isinstance(command.get("cmd"), str):
        return None
    target = path or socket_path()
    payload = (json.dumps(command, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(max(0.01, float(timeout)))
        sock.connect(target)
        sock.sendall(payload)
        chunks = []
        total = 0
        while total < 65536:
            data = sock.recv(4096)
            if not data:
                break
            chunks.append(data)
            total += len(data)
            if b"\n" in data:
                break
        raw = b"".join(chunks).split(b"\n", 1)[0].decode("utf-8", errors="replace")
        if not raw:
            return None
        reply = json.loads(raw)
        return reply if isinstance(reply, dict) else None
    except (OSError, ValueError, TypeError):
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def window_alive(path=None, timeout=0.05):
    return send_ipc({"cmd": "status"}, path=path, timeout=timeout) is not None


def _truthy_env(name):
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def spawn_disabled():
    return _truthy_env("STARLIGHT_CANVAS_NO_SPAWN") or (
        os.environ.get("STARLIGHT_CANVAS_AUTOSPAWN", "").strip().lower() in ("0", "false", "no", "off"))


def ensure_window(*, mode=None, dock=None, force=False):
    """Lazily start ``bin/starlight-canvas`` when no live window is present."""
    if window_alive():
        return True
    if spawn_disabled():
        return False
    if (not force and not _truthy_env("STARLIGHT_CANVAS_FORCE_SPAWN")
            and not os.environ.get("WAYLAND_DISPLAY")
            and not os.environ.get("DISPLAY")):
        return False
    launcher = os.environ.get("STARLIGHT_CANVAS_LAUNCHER", "").strip()
    if launcher:
        argv = [launcher]
    else:
        default = _ROOT / "bin" / "starlight-canvas"
        if not default.exists():
            return False
        argv = [str(default)]
    argv.append("--show")
    if mode in MODES:
        argv.extend(["--mode", mode])
    if dock in DOCKS:
        argv.extend(["--dock", dock])
    try:
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return True
    except OSError:
        return False


# ── Event hub (SSE) ───────────────────────────────────────────────
class EventHub:
    """Bounded fan-out for SSE subscribers; slow clients drop old events."""

    def __init__(self, max_queue=MAX_EVENTS):
        self._lock = threading.Lock()
        self._subscribers = set()
        self._max_queue = max(1, int(max_queue))

    def subscribe(self):
        channel = queue.Queue(maxsize=self._max_queue)
        with self._lock:
            self._subscribers.add(channel)
        return channel

    def unsubscribe(self, channel):
        with self._lock:
            self._subscribers.discard(channel)

    def subscriber_count(self):
        with self._lock:
            return len(self._subscribers)

    def publish(self, event):
        if not isinstance(event, dict):
            return 0
        with self._lock:
            targets = list(self._subscribers)
        delivered = 0
        for channel in targets:
            try:
                channel.put_nowait(dict(event))
                delivered += 1
            except queue.Full:
                try:
                    channel.get_nowait()
                except queue.Empty:
                    pass
                try:
                    channel.put_nowait(dict(event))
                    delivered += 1
                except queue.Full:
                    pass
        return delivered


def sse_format(event_name, payload):
    """Format one named SSE event."""
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"event: {event_name}\ndata: {data}\n\n".encode("utf-8")


# ── Canvas state machine ──────────────────────────────────────────
def _clean_text(value, limit=MAX_TOAST_CHARS):
    text = _ANSI.sub("", str(value if value is not None else ""))
    text = _CONTROL.sub(" ", text)
    text = " ".join(text.replace("\r", "\n").split())
    if len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


class CanvasServer:
    """Authoritative Canvas state shared by HTTP routes and the agent tool."""

    def __init__(self, *, hub=None, max_documents=MAX_DOCUMENTS, auto_spawn=True):
        self.hub = hub or EventHub()
        self._lock = threading.RLock()
        self._documents = OrderedDict()
        self._max_documents = max(1, int(max_documents))
        self.auto_spawn = bool(auto_spawn)
        self.current_id = None
        self.mode = "attached"
        self.dock = "right"
        self.visible = False
        self.keyboard = "on_demand"
        self.revision = 0
        self._last_window_reply = None

    # -- helpers --
    def _renderer(self):
        from canvas import renderer
        return renderer

    @staticmethod
    def _validate_mode(mode):
        if mode not in MODES:
            raise CanvasError("mode must be attached or detached.")
        return mode

    @staticmethod
    def _validate_dock(dock):
        if dock not in DOCKS:
            raise CanvasError("dock must be right, bottom_right, top_right, center or fullscreen.")
        return dock

    @staticmethod
    def _validate_keyboard(mode):
        if mode not in KEYBOARD_MODES:
            raise CanvasError("keyboard must be on_demand or none.")
        return mode

    def _bump(self):
        self.revision += 1
        return self.revision

    @staticmethod
    def _doc_meta(doc):
        doc_url = doc.get("doc_url") or f"/canvas/doc/{doc['id']}"
        return {
            "id": doc["id"],
            "title": doc.get("title") or "Starlight Canvas",
            "kind": doc.get("kind") or "html",
            "content_kind": doc.get("content_kind") or doc.get("kind") or "html",
            "sandbox": doc.get("sandbox") or "allow-scripts allow-same-origin",
            "created_at": doc.get("created_at"),
            "metadata": dict(doc.get("metadata") or {}),
            "filename": doc.get("filename"),
            "report_path": doc.get("report_path"),
            "report_name": doc.get("report_name"),
            "report_url": doc.get("report_url"),
            "doc_url": doc_url,
        }

    def _current_meta(self):
        if self.current_id is None:
            return None
        doc = self._documents.get(self.current_id)
        if doc is None:
            return None
        return self._doc_meta(doc)

    def snapshot(self):
        with self._lock:
            current = self._current_meta()
            return {
                "mode": self.mode,
                "dock": self.dock,
                "visible": self.visible,
                "keyboard": self.keyboard,
                "click_through": self.keyboard == "none",
                "revision": self.revision,
                "current": current,
                "documents": len(self._documents),
                "window_connected": bool(self._last_window_reply),
            }

    def _publish(self, name, **fields):
        with self._lock:
            payload = {"type": name, **fields, "state": self.snapshot()}
        self.hub.publish(payload)
        return payload

    def _notify_window(self, command):
        reply = send_ipc(command)
        self._last_window_reply = reply
        return reply

    def _show_window(self, *, spawn=True):
        if spawn and self.auto_spawn:
            ensure_window(mode=self.mode, dock=self.dock)
        return self._notify_window({"cmd": "show"})

    def _store(self, doc):
        self._documents[doc["id"]] = doc
        self._documents.move_to_end(doc["id"])
        while len(self._documents) > self._max_documents:
            old_id, _ = self._documents.popitem(last=False)
            if old_id == self.current_id:
                self.current_id = next(reversed(self._documents), None)

    def get_document(self, doc_id):
        if not isinstance(doc_id, str) or not _DOC_ID.match(doc_id):
            return None
        with self._lock:
            return self._documents.get(doc_id)

    # -- public operations --
    def render(self, payload):
        if not isinstance(payload, dict):
            raise CanvasError("Canvas render request must be a JSON object.")
        # Validate mode/dock early so a bad request does not persist a report.
        if payload.get("mode") is not None:
            self._validate_mode(payload.get("mode"))
        if payload.get("dock") is not None:
            self._validate_dock(payload.get("dock"))
        renderer = self._renderer()
        doc = renderer.render_document(payload)
        with self._lock:
            self._store(doc)
            self.current_id = doc["id"]
            if payload.get("mode") is not None:
                self.mode = payload["mode"]
            if payload.get("dock") is not None:
                self.dock = payload["dock"]
            self.visible = True
            self._bump()
            meta = self._doc_meta(doc)
            state = self.snapshot()
        message = f"Showing {meta['title']} in Starlight Canvas."
        if self.auto_spawn:
            ensure_window(mode=self.mode, dock=self.dock)
        self._notify_window({"cmd": "show", "mode": self.mode, "dock": self.dock})
        self._publish("load_document", document=meta)
        data = {**meta, "state": state}
        return {
            "status": "completed",
            "verified": True,
            "data": data,
            "message": message,
        }

    def open_history(self, name):
        renderer = self._renderer()
        html_text, csp, info = renderer.read_report(name)
        doc = {
            "id": "h-" + secrets.token_hex(6),
            "kind": "report",
            "content_kind": "report",
            "title": info.get("title") or info.get("name") or name,
            "html": html_text,
            "csp": csp,
            "sandbox": renderer.SANDBOX,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "metadata": {"bytes": info.get("bytes"), "format": "report"},
            "filename": info.get("name"),
            "report_path": info.get("path"),
            "report_name": info.get("name"),
            "report_url": info.get("url") or f"/canvas/history/{info.get('name')}",
            "doc_url": info.get("url") or f"/canvas/history/{info.get('name')}",
        }
        with self._lock:
            self._store(doc)
            self.current_id = doc["id"]
            self.visible = True
            self._bump()
            meta = self._doc_meta(doc)
            state = self.snapshot()
        if self.auto_spawn:
            ensure_window(mode=self.mode, dock=self.dock)
        self._notify_window({"cmd": "show", "mode": self.mode, "dock": self.dock})
        self._publish("load_document", document=meta)
        return {
            "status": "completed",
            "verified": True,
            "data": {**meta, "state": state},
            "message": f"Reopened {meta['title']} from Canvas history.",
        }

    def history(self):
        renderer = self._renderer()
        reports = []
        try:
            reports = renderer.list_history()
        except Exception:
            reports = []
        return {
            "status": "completed",
            "verified": True,
            "data": {"reports": reports, "state": self.snapshot()},
            "message": f"{len(reports)} saved Canvas report(s).",
        }

    def status(self):
        return {
            "status": "completed",
            "verified": True,
            "data": self.snapshot(),
            "message": _status_sentence(self.snapshot()),
        }

    def command(self, action, **fields):
        action = str(action or "").strip().lower()
        with self._lock:
            if action == "show":
                self.visible = True
                self._bump()
                state = self.snapshot()
                if self.auto_spawn:
                    ensure_window(mode=self.mode, dock=self.dock)
                self._notify_window({"cmd": "show", "mode": self.mode, "dock": self.dock})
                self._publish("show")
                return _ok("Canvas shown.", state)
            if action == "hide":
                self.visible = False
                self._bump()
                state = self.snapshot()
                self._notify_window({"cmd": "hide"})
                self._publish("hide")
                return _ok("Canvas hidden.", state)
            if action in ("set_mode", "mode", "attach", "detach"):
                if action == "attach":
                    mode = "attached"
                elif action == "detach":
                    mode = "detached"
                else:
                    mode = fields.get("mode")
                self._validate_mode(mode)
                self.mode = mode
                self._bump()
                state = self.snapshot()
                if self.auto_spawn:
                    ensure_window(mode=self.mode, dock=self.dock)
                self._notify_window({"cmd": "mode", "mode": mode})
                self._publish("set_mode", mode=mode)
                verb = "attached to the desktop overlay" if mode == "attached" else "detached as a window"
                return _ok(f"Canvas {verb}.", state)
            if action in ("set_dock", "dock"):
                dock = fields.get("dock") or fields.get("name")
                self._validate_dock(dock)
                self.dock = dock
                self._bump()
                state = self.snapshot()
                if self.auto_spawn:
                    ensure_window(mode=self.mode, dock=self.dock)
                self._notify_window({"cmd": "dock", "dock": dock})
                self._publish("set_dock", dock=dock)
                return _ok(f"Canvas dock set to {dock}.", state)
            if action == "toast":
                message = _clean_text(fields.get("message") or fields.get("text") or "")
                if not message:
                    raise CanvasError("toast requires a message.")
                level = fields.get("level") or "info"
                if level not in ("info", "ok", "warn", "error"):
                    level = "info"
                self._notify_window({"cmd": "toast", "message": message, "level": level})
                self._publish("toast", message=message, level=level)
                return _ok(message, self.snapshot())
            if action in ("set_keyboard", "keyboard"):
                keyboard = fields.get("keyboard") or fields.get("mode")
                self._validate_keyboard(keyboard)
                self.keyboard = keyboard
                self._bump()
                state = self.snapshot()
                self._notify_window({"cmd": "keyboard", "mode": keyboard})
                return _ok("Canvas keyboard mode updated.", state)
            if action in ("toggle_click_through", "click_through"):
                self.keyboard = "on_demand" if self.keyboard == "none" else "none"
                self._bump()
                state = self.snapshot()
                self._notify_window({"cmd": "keyboard", "mode": self.keyboard})
                return _ok(
                    "Canvas click-through enabled." if self.keyboard == "none"
                    else "Canvas click-through disabled.", state)
            if action == "status":
                return self.status()
            if action == "open_history":
                name = fields.get("name")
                if not isinstance(name, str) or not name.strip():
                    raise CanvasError("open_history requires a report name.")
                # open_history takes the state lock itself; release via RLock.
                return self.open_history(name)
        raise CanvasError(f"Unknown Canvas window action: {action or '(empty)'}.")


def _sanitize_sentence(text):
    return _clean_text(text, 400)


def _status_sentence(state):
    mode = state.get("mode", "attached")
    dock = state.get("dock", "right")
    current = state.get("current")
    title = current.get("title") if current else None
    visibility = "visible" if state.get("visible") else "hidden"
    if title:
        return f"Starlight Canvas is {visibility} ({mode}, {dock}) showing {title}."
    return f"Starlight Canvas is {visibility} ({mode}, {dock}) with no document loaded."


def _ok(message, state):
    return {
        "status": "completed",
        "verified": True,
        "data": {**state},
        "message": _sanitize_sentence(message),
    }


_CANVAS = None
_CANVAS_LOCK = threading.Lock()


def get_canvas():
    global _CANVAS
    with _CANVAS_LOCK:
        if _CANVAS is None:
            _CANVAS = CanvasServer()
        return _CANVAS


def reset_canvas():
    global _CANVAS
    with _CANVAS_LOCK:
        _CANVAS = None


# ── Shell HTML (served at GET /canvas) ────────────────────────────
SHELL_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; frame-src 'self'; img-src 'self' data: blob:; "
    "font-src data:; base-uri 'none'; form-action 'none'; object-src 'none'"
)

SHELL_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="__CSP__">
<title>Starlight Canvas</title>
<style>
:root{color-scheme:dark;--bg0:#04070d;--bg1:#08131f;--glass:rgba(10,22,38,.82);
--edge:rgba(100,200,255,.22);--fg:#dceeff;--muted:#86abc4;--accent:#5fd0ff;
--accent2:#8b7dff;--ok:#7fe3b0;--warn:#ffcc66;--err:#ff8a9c}
*{box-sizing:border-box}
html,body{margin:0;height:100%;overflow:hidden;background:
radial-gradient(900px 500px at 12% -10%,rgba(60,160,240,.16),transparent 60%),
radial-gradient(700px 500px at 100% 0%,rgba(139,125,255,.13),transparent 55%),
linear-gradient(160deg,var(--bg1),var(--bg0) 75%);color:var(--fg);
font-family:"Inter","Segoe UI",system-ui,sans-serif;font-size:14px}
#app{display:flex;flex-direction:column;height:100%;min-height:0}
header{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:8px 12px;
background:linear-gradient(180deg,rgba(12,28,46,.92),rgba(8,18,32,.78));
border-bottom:1px solid var(--edge);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px)}
.brand{display:flex;align-items:center;gap:8px;font-weight:600;letter-spacing:.04em;
color:#e9f7ff;white-space:nowrap}
.orb{width:11px;height:11px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#c9f4ff,var(--accent) 55%,#295f8f);
box-shadow:0 0 12px rgba(95,208,255,.75)}
#doc-title{color:var(--muted);font-size:12px;max-width:32vw;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.spacer{flex:1}
button,select{font:inherit;font-size:12px;color:var(--fg);background:rgba(95,208,255,.08);
border:1px solid rgba(95,208,255,.22);border-radius:8px;padding:4px 9px;cursor:pointer;
transition:background .15s,border-color .15s}
button:hover,select:hover{background:rgba(95,208,255,.16);border-color:rgba(95,208,255,.45)}
button.active{background:var(--accent);color:#05131f;border-color:var(--accent);font-weight:600}
select option{background:#0a1929;color:var(--fg)}
.chips{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.chip{font-size:11px;padding:3px 8px;border-radius:999px;background:rgba(95,208,255,.08);
border:1px solid rgba(95,208,255,.18);color:#a5d6eb}
.chip strong{color:#e7f7ff;font-weight:600}
.chip.warn{border-color:rgba(255,204,102,.5);color:#ffe0a0}
.chip.ok{border-color:rgba(127,227,176,.4);color:#c5ffe0}
main{position:relative;flex:1;min-height:0;display:flex}
#stage{flex:1;min-width:0;min-height:0;position:relative;background:transparent}
#frame{width:100%;height:100%;border:0;background:transparent;display:block}
#empty{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;
justify-content:center;gap:10px;color:var(--muted);padding:24px;text-align:center}
#empty strong{color:#d7efff;font-size:16px;font-weight:600}
.hidden{display:none!important}
#drawer{width:min(330px,80vw);border-left:1px solid var(--edge);background:rgba(7,17,30,.92);
display:flex;flex-direction:column;min-height:0;-webkit-backdrop-filter:blur(16px);backdrop-filter:blur(16px)}
.drawer-head{display:flex;align-items:center;justify-content:space-between;padding:10px 12px;
border-bottom:1px solid var(--edge);font-size:12px;letter-spacing:.05em;color:#bfe8fa;text-transform:uppercase}
#history-list{overflow:auto;flex:1;padding:8px;display:flex;flex-direction:column;gap:6px}
.history-item{text-align:left;width:100%;padding:8px 10px;border-radius:10px;border:1px solid transparent;
background:rgba(255,255,255,.025);display:flex;flex-direction:column;gap:2px}
.history-item:hover{border-color:rgba(95,208,255,.32);background:rgba(95,208,255,.08)}
.history-item .h-title{font-size:12.5px;color:#e3f5ff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.history-item .h-meta{font-size:10.5px;color:var(--muted)}
#toast{position:absolute;left:50%;bottom:18px;transform:translateX(-50%) translateY(14px);
padding:8px 14px;border-radius:10px;background:rgba(8,22,38,.94);border:1px solid var(--edge);
color:#e4f6ff;font-size:12.5px;box-shadow:0 12px 40px rgba(0,0,0,.5);opacity:0;
pointer-events:none;transition:opacity .18s,transform .18s;max-width:80%}
#toast.show{opacity:1;transform:translateX(-50%) translateY(0)}
#toast.warn{border-color:rgba(255,204,102,.5);color:#ffe0a0}
#toast.error{border-color:rgba(255,138,156,.5);color:#ffc2cb}
#toast.ok{border-color:rgba(127,227,176,.45);color:#c5ffe0}
.status-dot{width:6px;height:6px;border-radius:50%;background:var(--muted);display:inline-block;margin-right:5px}
.status-dot.live{background:var(--ok);box-shadow:0 0 8px rgba(127,227,176,.7)}
</style>
</head>
<body>
<div id="app">
  <header>
    <div class="brand"><span class="orb"></span>Starlight Canvas</div>
    <span id="doc-title" title="">No document</span>
    <div class="spacer"></div>
    <div class="chips">
      <span class="chip" id="chip-mode">attached</span>
      <span class="chip" id="chip-dock">right</span>
      <span class="chip" id="chip-power">power unknown</span>
      <span class="chip" id="chip-lock">unlocked</span>
      <span class="chip" id="chip-persona">persona default</span>
      <span class="chip" id="chip-link"><span class="status-dot" id="dot"></span>connecting</span>
    </div>
    <button id="btn-attach" type="button">Attach</button>
    <button id="btn-detach" type="button">Detach</button>
    <select id="dock-select" title="Dock preset" aria-label="Dock preset">
      <option value="right">Dock right</option>
      <option value="bottom_right">Bottom right</option>
      <option value="top_right">Top right</option>
      <option value="center">Center</option>
      <option value="fullscreen">Fullscreen</option>
    </select>
    <button id="btn-clickthrough" type="button" title="Toggle layer-shell click-through">Click-through</button>
    <button id="btn-history" type="button">History</button>
    <button id="btn-hide" type="button" title="Hide Canvas">Hide</button>
  </header>
  <main>
    <section id="stage">
      <iframe id="frame" title="Canvas document" sandbox="allow-scripts allow-same-origin"></iframe>
      <div id="empty">
        <strong>Starlight Canvas is ready</strong>
        <span>Ask Starlight to show a report, Markdown, image, or code file.</span>
      </div>
      <div id="toast" role="status"></div>
    </section>
    <aside id="drawer" class="hidden">
      <div class="drawer-head"><span>Report history</span><button id="btn-drawer-close" type="button">Close</button></div>
      <div id="history-list"></div>
    </aside>
  </main>
</div>
<script>
(function(){
  "use strict";
  var frame = document.getElementById("frame");
  var empty = document.getElementById("empty");
  var titleEl = document.getElementById("doc-title");
  var modeEl = document.getElementById("chip-mode");
  var dockEl = document.getElementById("chip-dock");
  var powerEl = document.getElementById("chip-power");
  var lockEl = document.getElementById("chip-lock");
  var personaEl = document.getElementById("chip-persona");
  var dotEl = document.getElementById("dot");
  var linkEl = document.getElementById("chip-link");
  var dockSelect = document.getElementById("dock-select");
  var drawer = document.getElementById("drawer");
  var historyList = document.getElementById("history-list");
  var toastEl = document.getElementById("toast");
  var currentId = null;
  var state = {mode:"attached", dock:"right", visible:true, click_through:false, current:null};
  var toastTimer = null;

  function setLink(live, text){
    dotEl.className = "status-dot" + (live ? " live" : "");
    linkEl.textContent = "";
    linkEl.appendChild(dotEl);
    linkEl.appendChild(document.createTextNode(text));
  }
  function toast(message, level){
    toastEl.textContent = message || "";
    toastEl.className = "show " + (level || "info");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function(){ toastEl.className = ""; }, 2800);
  }
  function applyState(s){
    if (!s) return;
    state = Object.assign(state, s);
    modeEl.textContent = state.mode;
    dockEl.textContent = state.dock;
    document.getElementById("btn-attach").classList.toggle("active", state.mode === "attached");
    document.getElementById("btn-detach").classList.toggle("active", state.mode === "detached");
    document.getElementById("btn-clickthrough").classList.toggle("active", !!state.click_through);
    if (dockSelect.value !== state.dock) dockSelect.value = state.dock;
    var root = document.getElementById("app");
    root.classList.toggle("hidden", state.visible === false);
  }
  function applyLiveStatus(s){
    if (!s || typeof s !== "object") return;
    var p = (s.power && typeof s.power === "object") ? s.power : {};
    var mode = p.power_mode || p.requested_mode || p.mode || "unknown";
    powerEl.textContent = "power " + String(mode).replace(/_/g, " ");
    var lock = (p.wake_lock && typeof p.wake_lock === "object") ? p.wake_lock : {};
    var locked = lock.locked === true;
    lockEl.textContent = locked ? "locked" : "unlocked";
    lockEl.classList.toggle("warn", locked);
    var persona = p.persona || s.persona || "default";
    personaEl.textContent = "persona " + String(persona).replace(/_/g, " ");
  }
  function pollLiveStatus(){
    fetch("/stats").then(function(r){ return r.ok ? r.json() : null; })
      .then(applyLiveStatus).catch(function(){});
  }
  function showDocument(doc){
    if (!doc || !doc.doc_url) return;
    if (currentId === doc.id && frame.getAttribute("src")) return;
    currentId = doc.id;
    titleEl.textContent = doc.title || "Document";
    titleEl.title = doc.title || "";
    dockEl.textContent = state.dock;
    empty.classList.add("hidden");
    frame.src = doc.doc_url + (doc.doc_url.indexOf("?") >= 0 ? "&" : "?") + "v=" + encodeURIComponent(doc.id);
  }
  function post(path, body){
    return fetch(path, {
      method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify(body || {})
    }).then(function(r){ return r.json().catch(function(){ return {status:"error", error:"Invalid response"}; }); })
      .catch(function(){ return {status:"error", error:"Canvas control unavailable"}; });
  }
  document.getElementById("btn-attach").addEventListener("click", function(){ post("/canvas/window", {action:"attach"}); });
  document.getElementById("btn-detach").addEventListener("click", function(){ post("/canvas/window", {action:"detach"}); });
  dockSelect.addEventListener("change", function(){ post("/canvas/window", {action:"dock", dock:dockSelect.value}); });
  document.getElementById("btn-clickthrough").addEventListener("click", function(){ post("/canvas/window", {action:"toggle_click_through"}); });
  document.getElementById("btn-hide").addEventListener("click", function(){ post("/canvas/window", {action:"hide"}); });
  document.getElementById("btn-history").addEventListener("click", function(){
    drawer.classList.toggle("hidden");
    if (!drawer.classList.contains("hidden")) loadHistory();
  });
  document.getElementById("btn-drawer-close").addEventListener("click", function(){ drawer.classList.add("hidden"); });

  function loadHistory(){
    historyList.textContent = "Loading…";
    fetch("/canvas/history").then(function(r){ return r.json(); }).then(function(payload){
      var reports = (payload && payload.data && payload.data.reports) || [];
      historyList.textContent = "";
      if (!reports.length){
        var none = document.createElement("div");
        none.className = "h-meta";
        none.textContent = "No saved reports yet.";
        historyList.appendChild(none);
        return;
      }
      reports.forEach(function(item){
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "history-item";
        var t = document.createElement("span");
        t.className = "h-title";
        t.textContent = item.title || item.name;
        var m = document.createElement("span");
        m.className = "h-meta";
        m.textContent = (item.created_at || "") + " · " + (item.bytes || 0) + " B";
        btn.appendChild(t); btn.appendChild(m);
        btn.addEventListener("click", function(){
          post("/canvas/history/open", {name:item.name}).then(function(res){
            if (res && res.status === "error") toast(res.error || "Could not open report", "error");
          });
        });
        historyList.appendChild(btn);
      });
    }).catch(function(){
      historyList.textContent = "Could not load history.";
    });
  }

  function handleEvent(name, data){
    if (!data) return;
    if (data.state) applyState(data.state);
    if (name === "state") {
      if (data.current) showDocument(data.current);
    } else if (name === "load_document") {
      if (data.state) applyState(data.state);
      showDocument(data.document);
      toast("Loaded " + ((data.document && data.document.title) || "document"), "ok");
    } else if (name === "set_mode") {
      applyState(data.state);
    } else if (name === "set_dock") {
      applyState(data.state);
    } else if (name === "show") {
      applyState(data.state);
    } else if (name === "hide") {
      applyState(data.state);
    } else if (name === "toast") {
      toast(data.message || "", data.level || "info");
    }
  }

  var source = null;
  function connect(){
    if (source) { try { source.close(); } catch (e) {} }
    source = new EventSource("/canvas/events");
    source.onopen = function(){ setLink(true, "live"); };
    source.onerror = function(){ setLink(false, "reconnecting"); };
    ["state","load_document","set_mode","set_dock","hide","show","toast"].forEach(function(name){
      source.addEventListener(name, function(ev){
        try { handleEvent(name, JSON.parse(ev.data)); } catch (err) {}
      });
    });
  }
  fetch("/canvas/state").then(function(r){ return r.json(); }).then(function(payload){
    if (payload && payload.data) {
      applyState(payload.data);
      if (payload.data.current) showDocument(payload.data.current);
    }
  }).catch(function(){});
  pollLiveStatus();
  setInterval(pollLiveStatus, 5000);
  connect();
})();
</script>
</body>
</html>
"""


def shell_html():
    return SHELL_HTML.replace("__CSP__", SHELL_HTML_CSP_ESCAPED())


def SHELL_HTML_CSP_ESCAPED():
    return (SHELL_CSP.replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))
