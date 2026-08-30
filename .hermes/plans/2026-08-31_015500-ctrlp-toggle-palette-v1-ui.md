# Ctrl+P Toggle Control Palette for v1 Voice UI — Implementation Plan

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Add a Ctrl+P command/toggle palette overlay to the v1 "STARLIGHT VOICE LIVE" dashboard — a modern, futuristic, scrollable switchboard where the user sees ALL options, toggles them on/off, and changes values live, without leaving the dashboard.

**Architecture:** The v1 UI is a Rich `Live` dashboard (`engines/voice/voice_tui.py`) whose input is currently a raw-mode stdin thread (type-to-talk, being added by Task 6–7 in flight). The palette is a **modal overlay mode**: the same input thread, when Ctrl+P is detected, switches global `MODE = 'palette'`; render loop replaces the dashboard body with a scrollable palette table; arrow keys/j/k navigate, Enter/Space toggles or cycles value, Esc/q returns to dashboard. Every toggle action is REAL — POST to the live config API on :8760 or run the switchboard action; nothing cosmetic.

**Tech Stack:** Python 3.11, Rich (Table/Panel/Align), raw-mode termios input thread, HTTP POST via urllib to :8760 `/config` `/mic` `/wake/test` `/chat`, plus local UI prefs (refresh interval) via a module dict.

---

## Deep-research findings (verified live 2026-08-31)

**The backend toggle surface already exists — all on `127.0.0.1:8760`:**

`GET /config` returns live values; `POST /config` (in `engines/voice/main.py:1240-1297`) accepts validated writes:
- `{"wake_enabled": bool}` — wake on/off (threshold 0.3 vs 1.0)
- `{"vad": {"silence_threshold": 0.1–5.0, "speech_confidence": 0.05–0.95}}`
- `{"wake": {"threshold": {"moonlight": 0.01–1.0, "zero_two": 0.01–1.0}}}`
- `{"barge_in": {"rms_threshold": 0.01–1.0, "rms_duration": 0.05–3.0}}`
- Every change is validated, applied live to PIPELINE, logged as `ConfigChanged` (shows in EVENT BUS panel!)

`POST /mic` `{"device": "default"|"analog"|"bluetooth"|<idx>}` — mic input switch (clean restart, memory persists)
`POST /wake/test` `{"persona": "moonlight"|"zero_two"}` — fire synthetic wake
`POST /chat` `{"text": ...}` — type-to-talk (Task 6 uses this)
`POST /tts/playing` — playback state

**CLI actions** (via `realtime_voice.py` GPU dict, lines 411+, verified Task 1): `voice mode local|omni|both` (writes /tmp/starlight_voice_mode), `voice gpu on|off` (systemctl parakeet-asr + moonlight-tts).

**v1 input today:** no getch/termios in voice_tui.py yet — Task 6–7 (in flight) adds `CHAT_INPUT` + `_input_thread` raw-mode reader with Tab-persona and Enter-submit. **This plan builds on that thread** — Ctrl+P (0x10) flips a `UI_STATE['mode']` between 'dash' and 'palette'.

**v2 reference** (`voice_tui_v2.py:1045+`) has the raw-mode pattern to copy: `termios.tcgetattr`/`tty.setcbreak`, `sys.stdin.read(1)`, restore on exit.

---

### Task 1: Palette state + Ctrl+P mode switch in the input thread

**Objective:** Ctrl+P toggles between dashboard and palette mode; palette renders as an overlay.

**Files:**
- Modify: `engines/voice/voice_tui.py` (the `_input_thread` from Task 6; add `UI_STATE` module dict)

**Step 1:** Add module state near CHAT_INPUT (Task 6's dict):
```python
UI_STATE = {
    "mode": "dash",            # 'dash' | 'palette'
    "palette_sel": 0,           # selected row index
    "palette_ack": "",          # last action feedback ("wake off ✓" etc.)
}
PALETTE_ITEMS = []  # built in Task 2 (list of dicts)
```

**Step 2:** In `_input_thread`, before the existing character handling, intercept:
```python
if ch == "\x10":                     # Ctrl+P
    UI_STATE["mode"] = ("palette" if UI_STATE["mode"] == "dash" else "dash")
    UI_STATE["palette_sel"] = 0
    UI_STATE["palette_ack"] = ""
    continue
if UI_STATE["mode"] == "palette":
    _palette_key(ch)                 # Task 3
    continue
# ... existing dash-mode handling (type-to-talk) unchanged
```

**Step 3:** In `main()`'s Live loop, render by mode:
```python
while True:
    time.sleep(REFRESH_INTERVAL)
    if UI_STATE["mode"] == "palette":
        live.update(build_palette())
    else:
        live.update(build_dashboard())
```

**Step 4:** Verify: `python3 -c "import ast; ast.parse(open('engines/voice/voice_tui.py').read()); print('SYNTAX OK')"` — then tmux: launch, `tmux send-keys -t v1 C-p`, capture — expect palette frame (Task 2 makes it real; a stub Panel "PALETTE (loading items…)" is fine for this task).

**Step 5:** Commit: `git commit -m "ui(v1): Ctrl+P palette mode scaffolding — mode switch + overlay render path"`

### Task 2: Palette item registry + futuristic render

**Objective:** The scrollable palette itself — all options with live values, selection cursor, dim/active styling, section headers (modern glassy minimal per Starlight's taste: no heavy sci-fi).

**Files:**
- Modify: `engines/voice/voice_tui.py` (add `get_config()`, `build_palette()`)

**Step 1:** Config fetcher + registry (REAL values from GET /config; state resolved at build time so values are always live):
```python
def get_config():
    return curl_json("http://127.0.0.1:8760/config")

def palette_items():
    cfg = get_config() or {}
    mode_file = "/tmp/starlight_voice_mode"
    try: cur_mode = open(mode_file).read().strip() or "both"
    except OSError: cur_mode = "both"
    wake_thr = (cfg.get("wake") or {}).get("threshold", {})
    wake_on = 0.3 <= float(wake_thr.get("moonlight", 0.3)) <= 0.5
    return [
        # (section, label, value, kind, action_key)
        ("VOICE",  "Wake words",            "on" if wake_on else "off", "toggle", "wake"),
        ("VOICE",  "Wake thr · moonlight",   f"{wake_thr.get('moonlight', 0.3):.2f}", "cycle:0.10:0.90:0.05", "wake_moon"),
        ("VOICE",  "Wake thr · zero_two",   f"{wake_thr.get('zero_two', 0.3):.2f}", "cycle:0.10:0.90:0.05", "wake_zt"),
        ("VOICE",  "VAD silence",           f"{(cfg.get('vad') or {}).get('silence_threshold', 0.9):.1f}s", "cycle:0.3:3.0:0.1", "vad_sil"),
        ("VOICE",  "Barge-in RMS",          f"{(cfg.get('barge_in') or {}).get('rms_threshold', 0.06):.2f}", "cycle:0.02:0.20:0.01", "bi_rms"),
        ("PIPELINE", "LLM mode",            cur_mode, "cycle:local:omni:both", "llm_mode"),
        ("PIPELINE", "GPU models",          "loaded" if is_active("parakeet-asr") else "off", "toggle", "gpu"),
        ("PIPELINE", "Mic input",           (get_voice_loop_stats().get("capture") or {}).get("device_label", "analog"), "cycle:default:analog", "mic"),
        ("TEST",   "Fire wake · moonlight", "→", "action", "test_moon"),
        ("TEST",   "Fire wake · zero_two",  "→", "action", "test_zt"),
        ("UI",     "Refresh interval",      f"{REFRESH_INTERVAL*1000:.0f}ms", "cycle:100:1000:100", "refresh"),
    ]
```

**Step 2:** `build_palette()` — a Rich Table inside a Panel (title `⚙ CONTROL PALETTE`, border C_MOONLIGHT, box.ROUNDED), columns: `●/○` cursor (selected row `●` in C_MOONLIGHT bold, others `○` dim), label (white; section header rows in C_ACCENT bold with blank value), value right-aligned (toggles: on=C_HEALTHY/off=C_FAILED; cycles: C_ACCENT). Scroll: window of 12 rows around `palette_sel` with `↑↓ more` indicator when hidden rows exist. Footer line inside panel: `↑↓ move · ⏎/space toggle · tab cycle · esc close` + `UI_STATE["palette_ack"]` in C_HEALTHY (fades after 3s). When palette open, `build_palette()` returns a full-screen Layout (header + palette + footer) so it feels like a modal.

**Step 3:** Verify: tmux launch → `send-keys C-p` → capture: expect table with all rows + live values (wake thr 0.30, GPU loaded, mic analog).

**Step 4:** Commit: `git commit -m "ui(v1): Ctrl+P palette — live-value registry + scrollable glassy table render"`

### Task 3: Palette actions — every toggle does something real

**Objective:** Enter/Space executes; Tab cycles values; feedback line confirms.

**Files:**
- Modify: `engines/voice/voice_tui.py` (add `_palette_key()`, `do_palette_action()`)

**Step 1:** Key handler:
```python
def _palette_key(ch):
    items = [i for i in palette_items() if i[3] != "section"]
    # navigate
    if ch in ("\x1b[A", "k"): UI_STATE["palette_sel"] = max(0, UI_STATE["palette_sel"]-1)
    elif ch in ("\x1b[B", "j"): UI_STATE["palette_sel"] = min(len(items)-1, UI_STATE["palette_sel"]+1)
    elif ch in ("\x1b", "q"): UI_STATE["mode"] = "dash"
    elif ch in ("\r", "\n", " "): do_palette_action("toggle")
    elif ch == "\t": do_palette_action("cycle")
```

**Step 2:** Action executor (all REAL):
```python
def post_config(payload):
    req = urllib.request.Request("http://127.0.0.1:8760/config",
        data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=5)

def do_palette_action(kind):
    items = [i for i in palette_items() if i[3] != "section"]
    sec, label, val, vkind, key = items[UI_STATE["palette_sel"]]
    try:
        if key == "wake":  # toggle wake on/off
            on = not (val == "on")
            post_config({"wake_enabled": on}); UI_STATE["palette_ack"] = f"wake {'on' if on else 'off'} ✓"
        elif key in ("wake_moon", "wake_zt"):
            who = "moonlight" if key == "wake_moon" else "zero_two"
            v = _cycle_float(val, 0.10, 0.90, 0.05) if kind == "cycle" else float(val)
            post_config({"wake": {"threshold": {who: round(v, 2)}}}); ack f"{who} thr {v:.2f} ✓"
        elif key == "vad_sil": post_config({"vad": {"silence_threshold": _cycle_float(val, 0.3, 3.0, 0.1)}}); ack
        elif key == "bi_rms":  post_config({"barge_in": {"rms_threshold": _cycle_float(val, 0.02, 0.20, 0.01)}}); ack
        elif key == "llm_mode": next_mode = {"local": "omni", "omni": "both", "both": "local"}[val]; write /tmp/starlight_voice_mode; ack
        elif key == "gpu":  # systemctl parakeet-asr + moonlight-tts on/off (pattern from realtime_voice.py:683)
            on = val != "loaded"
            for svc in ("parakeet-asr", "moonlight-tts"):
                subprocess.run(["systemctl", "--user", "start" if on else "stop", svc], capture_output=True)
            ack f"gpu models {'loaded' if on else 'off'} ✓"
        elif key == "mic": dev = "analog" if val == "default" else "default"
            POST /mic {"device": dev}; ack "mic → {dev} (restarting loop)"
        elif key == "test_moon" or key == "test_zt":
            POST /wake/test {"persona": ...}; ack "wake fired — speak now"
        elif key == "refresh": UI-level only: REFRESH_INTERVAL = _cycle_int(val, 100, 1000, 100)/1000; ack
    except Exception as e:
        UI_STATE["palette_ack"] = f"✗ {e}"
```
(`_cycle_float(cur, lo, hi, step)` = `lo if float(cur) + step > hi else float(cur) + step`.)

**Step 3:** Verify REAL effects, each visible in the dashboard after Esc:
1. Palette → wake off → Esc → curl `:8760/config` shows moonlight threshold **1.0** ✓
2. Palette → wake on → threshold back to 0.3 ✓
3. Palette → VAD silence 0.9→1.0 → `/config` reflects ✓ (and EVENT BUS panel shows a `ConfigChanged` event — the palette proving itself in the UI!)
4. Tab on LLM mode: both→local→omni ✓ (footer mode text changes after Esc)
5. `send-keys C-p`, navigate down 2, Enter, capture shows value changed ✓

**Step 4:** Commit: `git commit -m "ui(v1): palette actions — live toggles via POST /config, gpu/mic/wake-test controls"`

### Task 4: Polish + regression + push

**Objective:** Fitting the futuristic-but-minimal taste; prove nothing broke; ship.

**Files:**
- Modify: `engines/voice/voice_tui.py` (small polish), `cli/switchboard.py:2063` (help line)

**Step 1:** Polish: palette title `⚙ CONTROL PALETTE · ⌃P`; section rows get subtle separator; selection row gets `on default` background tint via Rich style `"on #1E1B2E"` (the v1 C_BG — glass tile, not neon). Ack line auto-clears after 3s (timestamp check in build_palette).

**Step 2:** Help text (switchboard.py:2063): `voice ui — v1 dashboard (Ctrl+P control palette)`.

**Step 3:** Full regression (all must pass):
```bash
# v1 dashboard renders with all panels + no traceback (20s tmux run)
tmux new-session -d -s r1 -x 150 -y 45 'python3 engines/voice/voice_tui.py'; sleep 15
tmux capture-pane -t r1 -p | grep -cE "MEMORY|LAST TURN|GPU|EVENT BUS"   # expect ≥4
# palette opens, toggles, closes
tmux send-keys -t r1 C-p; sleep 1; tmux capture-pane -t r1 -p | grep "CONTROL PALETTE"
tmux send-keys -t r1 j j; tmux send-keys -t r1 ' '; sleep 1; tmux capture-pane -t r1 -p | grep "✓"
tmux send-keys -t r1 Escape; tmux kill-session -t r1
# type-to-talk still works (Task 6 feature), v2 fallback still imports
python3 -c "from engines.voice.voice_tui_v2 import main; print('v2 import OK')"
# stack healthy
curl -s localhost:8760/health; systemctl --user is-active parakeet-asr starlight-voice-loop
```

**Step 4:** Commit + push: `git add -A && git commit -m "ui(v1): Ctrl+P control palette — live switchboard overlay" && git push origin master:main`

---

## Risks & tradeoffs

- **Input thread is single consumer** — Ctrl+P must be intercepted BEFORE type-to-talk handling; while palette is open, typed chars go to palette (j/k) not the chat line (clear chat line on open).
- **Race on REFRESH_INTERVAL** — written by palette, read by main loop; float assignment is atomic in CPython, safe.
- **GPU toggle stops TTS** — stopping `moonlight-tts` mid-speech is fine (barge-in handles), but the palette should ack honestly ("gpu off ✓ — 4.3GB freed").
- **Rich overlay** isn't true alpha-glass; emulate with `on #1E1B2E` background + dim borders (matches Starlight's modern-minimal glass taste, no sci-fi clutter).
- Task 6–7 (type-to-talk + live ASR) is IN FLIGHT from the previous batch — this plan's Task 1 depends on its `_input_thread`; if it hasn't landed, this plan's Task 1 includes the minimal thread itself (pattern from voice_tui_v2.py:1045).

## Open questions

- Mic cycle only lists default/analog — add bluetooth if `get_voice_loop_stats().capture` exposes more (deferred; YAGNI).
- Should palette also expose backchannel toggle? `/config` POST doesn't accept it yet — needs a backend addition (deferred; noted for next iteration).
