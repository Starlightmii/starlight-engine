# Starlight Canvas (Phase 3)

Starlight Canvas is a native Wayland/Hyprland document overlay/window that renders
HTML, Markdown, reports, images, JSON/YAML and code inside Starlight's own UI with
**zero GPU VRAM**: WebKitGTK is forced onto the CPU/SHM software path and the
renderer never loads a model or touches LLM/ASR/TTS launch scripts.

## Components

| Piece | Path | Runs in |
|---|---|---|
| Renderer | `engines/voice/canvas/renderer.py` | Voice service / project venv |
| State, SSE, shell UI, tool dispatch | `engines/voice/canvas/server.py` | Voice service (`127.0.0.1:8760`) |
| Native GTK4/WebKit shell | `engines/voice/canvas/window.py` | System `/usr/bin/python3` |
| Thin launcher | `bin/starlight-canvas` | Any shell |
| Optional user unit | `services/starlight-canvas.service` | `systemd --user` |

The native shell is deliberately thin: it loads `http://127.0.0.1:8760/canvas`
and exposes a newline-JSON Unix socket (`$XDG_RUNTIME_DIR/starlight-canvas.sock`)
for sub-50 ms attach/detach/dock/hide/keyboard controls. All rendering and state
remain in the loopback voice service.

## Arch packages

The host must provide the native stack (`python-gobject`/PyGObject is already
present on the current machine; the WebKit and layer-shell libraries are not):

```bash
sudo pacman -S --needed gtk4 webkitgtk-6.0 gtk4-layer-shell python-gobject
```

Missing packages are reported without running `sudo` automatically, both by
`bin/starlight-canvas` and from `python -c
'import canvas.window as w; print(w.toolkit_status())'` under `/usr/bin/python3`.

The renderer itself only needs the project venv (`markdown`, `pygments`, `yaml`
are optional; a stdlib Markdown fallback is built in).

## Mandatory zero-VRAM environment

`canvas/window.py` sets these before importing GTK/WebKit, and preloads
`libgtk4-layer-shell.so` with `ctypes.CDLL` **before** importing `gi`:

```
WEBKIT_DMABUF_RENDERER_FORCE_SHM=1
WEBKIT_DISABLE_DMABUF_RENDERER=0     # never 1
WEBKIT_DISABLE_COMPOSITING_MODE=1
GSK_RENDERER=cairo
__NV_DISABLE_EXPLICIT_SYNC=1
```

The WebView also sets `HardwareAccelerationPolicy.NEVER`, disables WebGL,
media streams and developer extras. Do not run this under a GPU wrapper.

## Usage

```bash
# Lazy auto-spawn usually handles this; foreground run for debugging:
bin/starlight-canvas --show

# One-shot controls against the running instance (Unix socket):
bin/starlight-canvas --mode attached|detached
bin/starlight-canvas --dock right|bottom_right|top_right|center|fullscreen
bin/starlight-canvas --keyboard on_demand|none
bin/starlight-canvas --click-through
bin/starlight-canvas --toast "Build finished"
bin/starlight-canvas --hide
bin/starlight-canvas --status
bin/starlight-canvas --quit
```

Single-instance safety uses an advisory `flock` on
`$XDG_RUNTIME_DIR/starlight-canvas.lock`; a second process forwards its command
over the socket and exits.

### Tool and voice routing

One compact `canvas` tool is exposed (actions `show_html`, `show_markdown`,
`open_file`, `attach`, `detach`, `dock`, `hide`, `show`, `status`). Explicit
Canvas/visual/report/window requests route to the bounded agent worker with at
most four schemas; `converse` turns always receive zero tools. `system_care`
scans accept `show_in_canvas=true` to push the full Markdown report to Canvas
while speaking a short 2–3 sentence summary.

### HTTP routes (loopback only)

- `GET /canvas` — glass shell UI (header controls + history drawer)
- `GET /canvas/events` — SSE (`state`, `load_document`, `set_mode`, `set_dock`, `hide`, `show`, `toast`)
- `GET /canvas/state`, `GET /canvas/history`, `GET /canvas/history/<name>`
- `GET /canvas/doc/<id>` — sandboxed document served with strict CSP + `nosniff`
- `POST /canvas/render` — `{kind, title, content?, path?, mode?, dock?}`
- `POST /canvas/window` — `{action, ...}` controls
- `POST /canvas/history/open` — reopen a persisted report

All routes enforce loopback peer, loopback `Host`, and loopback `Origin` checks.

### Persistence

Rendered documents persist as self-contained HTML reports under
`data/canvas_reports/<timestamp>_<slug>.html` (override with
`STARLIGHT_CANVAS_REPORTS_DIR`). The shell's History drawer lists and reopens
them. File opens are validated against allowed roots (repo, `data/`, agent
workspace, and `STARLIGHT_CANVAS_ALLOWED_ROOTS`); traversal and symlink escapes
are rejected.

### Security model

Generated pages carry a strict CSP (`default-src 'none'`, no remote scripts,
styles, frames or connections) and are rendered inside a sandboxed iframe
(`allow-scripts allow-same-origin`) so toolbar zoom controls can run. HTML from
files is sanitized/isolated; remote/scripted content requires the explicit
`allow_scripts`/`allow_remote` request flags used only by trusted callers.

## Hyprland window rule snippet

```conf
# Detached Starlight Canvas window (overlay layer-shell surfaces are unmanaged)
windowrulev2 = float, class:^(starlight-canvas)$, title:^(Starlight Canvas)$
windowrulev2 = size 70% 75%, class:^(starlight-canvas)$, title:^(Starlight Canvas)$
windowrulev2 = center, class:^(starlight-canvas)$, title:^(Starlight Canvas)$
windowrulev2 = opacity 0.97 0.95, class:^(starlight-canvas)$
```

The attached mode uses `gtk4-layer-shell` (`OVERLAY` layer, namespace
`starlight-canvas`, keyboard mode `ON_DEMAND`, click-through toggles to `NONE`)
and does not need a Hyprland rule.

## Optional user service

```bash
mkdir -p ~/.config/systemd/user
cp services/starlight-canvas.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now starlight-canvas.service
```

Without the unit, the voice service auto-spawns the window lazily on the first
Canvas render and forwards state over the Unix socket.

## Verification

Headless tests live in `engines/voice/tests/test_canvas_renderer.py`,
`test_canvas_window_ipc.py` and `test_canvas_routing.py`. The live GTK/WebKit
window requires the Arch packages above and a Wayland session, so it is not
started by the test suite.

## Current host status

As of 2026-12-17, `/usr/bin/python3` has PyGObject and Gtk 4.0 importable, but
`libgtk4-layer-shell.so`, `libwebkitgtk-6.0.so.4`, `gi.repository.WebKit` and
`gi.repository.Gtk4LayerShell` are **not installed** on this machine. Install
the Arch packages above before running the native window.
