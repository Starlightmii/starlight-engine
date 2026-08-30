# v1 Voice UI v2 — Full Replies, Panel Tabs, Login+Intro, Workers, System State, Smooth Typing

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Fix the truncated LAST TURN / HER MIND panels (word-wrap full replies), add Alt+1..9 switchable panel pages (SYSTEM STATE, WORKERS), a login screen (password "starlight") with intro animation, smooth-typing feel for the chat box, a dynamic top header, and cross-awareness in the persona system prompts (Moonlight/Zero Two/mi + 26 workers know each other) — all synced with the new main-branch voice-engine changes (26 Pocket workers registry, mi persona, Pocket stack).

**Architecture:** v1 UI (`engines/voice/voice_tui.py`, Rich Live dashboard + raw-mode input thread) gains a page-state machine (`UI_STATE["page"]`) — Alt+1..9 (and the palette) switch PAGE LAYOUTS; the login gate is a pre-dashboard mode that blocks rendering until "starlight" is typed; word-wrap via Rich `Text.wrap` per panel fixes truncation. Backend changes are additive only: `/last_result` returns the FULL response (no `[:80]` cut), and `PERSONA_PROMPTS` gains a shared-awareness block + worker prompts are generated from the registry.

**Tech Stack:** Python 3.11, Rich (Layout/Panel/Table/Text.wrap), termios raw-mode, YAML registry (voices.yaml), HTTP (:8760), tmux verification.

---

## Deep-research findings (verified 2026-08-31)

**Why LAST TURN shows partial replies:** `engines/voice/main.py:655-660` and `:1377-1383` both log `VoiceLoopComplete` with `"response": ...[:80]` — **the backend truncates to 80 chars** before the UI ever sees it. `/last_result` (line 1116) just replays that. Fix must be backend-side: raise the cap (e.g. `[:400]`) in BOTH log_event calls.
**Why HER MIND cuts:** `make_her_mind()` truncates to `[:44]` on ONE line, and panels are height-squeezed. Fix: word-wrap to panel width × available rows.
**New main-branch changes to absorb:**
- **26 Pocket voice workers** (commit d5c5965 + voices.yaml): full named staff — 14 under moonlight (cosette "gentle reader", fantine "warm comfort", jean "steady narrator", javert "precise announcer", juergen, mary, jane, george, vera, anna, estelle, bill_boerst, stuart_bell, paul "weather voice"), 11 under zero_two (marius, giovanni, alba, eponine, azelma, caro_davy, rafael, eve, peter_yearsley, michael, charles), 1 under mi (lola). API: `engines/voice/persona.py` — `load_workers()`, `worker_supervisor()`, `workers_by_supervisor()`; adapter `:9881/health` lists `voices: sorted(VOICE_REFS)`.
- **mi persona** (c40ebeb): full PERSONA_PROMPTS entry (voice_loop.py:157-169), wake-collision fix.
- **System state available:** `/sysmon` (snapshot + alerts — currently 1 crit alert), `/body` (vitality/cells), `/heartbeat` (currently empty), `/perf`, `SystemMonitor` auto-heals services and SPEAKS warnings when idle.
- **Persona prompts today** (voice_loop.py:130-170): moonlight/zero_two/mi are isolated — no mention of each other or the workers. `realtime_voice.py:43-60` duplicates the prompts (stale copy).

**Current UI input flow:** raw-mode `os.read` thread → CHAT/UI_STATE dicts → `main()` Live loop (REFRESH_INTERVAL 0.3s, refresh_per_second=4). Login screen doesn't exist. No page system — one hardcoded layout.

---

### Task 1: Backend — full replies in /last_result

**Objective:** The UI can only show what the backend keeps — stop cutting responses at 80 chars.

**Files:**
- Modify: `engines/voice/main.py:657` and `:1379` (both `"response": ...[:80]`)

**Step 1:** In BOTH log_event calls change:
```python
                        "response": result.get("response", "")[:80],
```
to
```python
                        "response": result.get("response", "")[:600],
```
(and same for transcript `[:80]` → `[:300]` in both places — long user commands matter too).

**Step 2:** Restart voice loop: `systemctl --user restart starlight-voice-loop` (memory persists via JSONL).

**Step 3:** Verify: `starlight chat "tell me a long story about the moon"` (or type in UI), then `curl -s localhost:8760/last_result | python3 -c "import json,sys; print(len(json.load(sys.stdin)['response']))"` — expect > 80.

**Step 4:** Commit: `git commit -m "fix(voice): /last_result keeps full replies (600 chars, was 80)"`

### Task 2: UI — word-wrap LAST TURN + HER MIND + smooth typing

**Objective:** Panels show complete wrapped paragraphs; typing feels instant.

**Files:**
- Modify: `engines/voice/voice_tui.py` (`make_last_turn`, `make_her_mind`, textbox render)

**Step 1:** Word-wrap helper + rewritten panels:
```python
def wrap_text(text, width, max_lines, style):
    """Wrap to panel width, cap lines, ellipsis if longer."""
    lines = textwrap.wrap(text, width=width) or [""]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:width-1] + "…"
    out = Text()
    for i, ln in enumerate(lines):
        out.append(ln, style=style)
        if i < len(lines) - 1:
            out.append("\n")
    return out
```
(add `import textwrap` at top). `make_last_turn`: panel available width ≈ 46 (center column at 150 cols) — compute `wrap_w = 44`, show up to 4 wrapped lines for `her:` (C_MOONLIGHT/C_ZERO_TWO by persona), 1 line for `you:`, keep `▶ next:` line. `make_her_mind`: wrap `d['text']` to 3 lines at wrap_w from the right column (~46).
**Step 2:** Smooth typing: in `main()` Live loop add `live.refresh()` isn't enough — instead set `REFRESH_INTERVAL = 0.12` default (was 0.3) AND in the input thread, after every buffer-mutating key (`CHAT["buffer"] += ch` / backspace / submit), nudge an `Event`: add module-level `RENDER_NOW = threading.Event()`; input thread calls `RENDER_NOW.set()` after each keystroke; main loop:
```python
    while True:
        RENDER_NOW.wait(timeout=REFRESH_INTERVAL)
        RENDER_NOW.clear()
        ...render...
```
Typing now appears within ~1 frame (16-120ms) instead of up to 300ms.
**Step 3:** Verify: tmux run; type `hello starlight this is a long message` — chars appear immediately as typed (capture 2 frames 100ms apart mid-typing shows buffer growing); send a long-reply chat; LAST TURN shows wrapped multi-line `her:` (no box-cut mid-word).
**Step 4:** Commit: `git commit -m "ui(v1): word-wrapped full replies + instant typing (12fps + render-nudge)"`

### Task 3: Login screen + intro

**Objective:** A cinematic gate before the dashboard: password `starlight`, then a short animated intro, then the dashboard.

**Files:**
- Modify: `engines/voice/voice_tui.py` (`main()` — insert login phase before Live loop)

**Step 1:** Login state + handler (complete code):
```python
LOGIN = {"ok": False, "buf": "", "tries": 0, "phase": "pass"}  # pass → intro → dash
INTRO_LINES = [
    ("🌙 STARLIGHT ENGINE", C_MOONLIGHT),
    ("voice core online · parakeet listening · 3 personas · 26 workers", C_DIM),
    ("GPT-SoVITS + Pocket fallback · Qwen3.5-0.8B local · OmniRouter", C_DIM),
    ("", C_DIM),
    ("welcome back, Starlight.", C_ACCENT),
]
```
In `_input_thread`, BEFORE the dash-mode handling (but after palette), add:
```python
            if not LOGIN["ok"]:
                if ch in ("\r", "\n"):
                    if LOGIN["buf"].strip() == "starlight":
                        LOGIN["ok"] = True
                        LOGIN["phase"] = "intro"
                        LOGIN["intro_t0"] = time.time()
                    else:
                        LOGIN["tries"] += 1
                        LOGIN["buf"] = ""
                elif ch in ("\x7f", "\x08"):
                    LOGIN["buf"] = LOGIN["buf"][:-1]
                elif ch >= " " or ord(ch) > 127:
                    LOGIN["buf"] += ch
                continue
```
**Step 2:** `make_login()` render: centered Panel "🔒 ACCESS" with a masked input `●` per char + hint; wrong try shows `access denied ×N` in C_FAILED. `make_intro()`: intro lines fade in one per 0.4s (compare `time.time() - intro_t0`), then auto-switch `LOGIN["phase"] = "dash"` after all lines + 1s. In `main()`'s Live loop:
```python
        if not LOGIN["ok"]:
            live.update(make_login())
        elif LOGIN["phase"] == "intro":
            live.update(make_intro())
        elif UI_STATE["mode"] == "palette": ...
```
(also `RENDER_NOW.set()` from login Enter so the gate flips instantly).
**Step 3:** Verify: tmux run — first frame shows `🔒 ACCESS` (no dashboard); `send-keys 'starlight' Enter` — intro lines appear one-by-one (capture 3 frames 0.5s apart shows progression), then dashboard. Wrong password (`send-keys 'wrong' Enter`) shows denied, still locked.
**Step 4:** Commit: `git commit -m "ui(v1): login gate (pass: starlight) + staggered intro sequence"`

### Task 4: Panel pages — Alt+1..9 switching

**Objective:** The dashboard becomes PAGES of layouts; keys switch them. Top header shows which page + dynamic stats.

**Files:**
- Modify: `engines/voice/voice_tui.py` (UI_STATE, `PAGES` registry, `build_page(n)`, input thread Alt detection, `make_header`)

**Step 1:** Pages + state:
```python
PAGES = ["main", "system", "workers"]      # Alt+1 Alt+2 Alt+3
UI_STATE["page"] = 0
```
`build_dashboard()` → dispatch: `build_main_page()` (current layout as-is), `build_system_page()` (Task 5), `build_workers_page()` (Task 6). Input thread: Alt is `\x1b` + char (kitty/tmux send `\x1b1`..`\x1b3` for Alt+1..3) — in the dash branch:
```python
            if ch == "\x1b" and UI_STATE["mode"] == "dash":
                # peek: Alt+N page switch?
                import select as _sel
                r, _, _ = _sel.select([fd], [], [], 0.03)
                if r:
                    n = os.read(fd, 1).decode()
                    if n in "123":
                        UI_STATE["page"] = int(n) - 1
                        continue
                _drain_escape(fd)
                continue
```
(placed in the LOGIN-gated dash section, before type-to-talk).
**Step 2:** Header: after `🔒 Starlight` append ` │ Alt+1-3: [main|system|workers]` with the ACTIVE page name bright (`PAGES[UI_STATE['page']]`), others dim. Also make the header DYNAMIC (user ask: "top ui panel box should show dynamic things"): add live `uptime` from `get_engine_metrics()` and the event-bus events/min (from `make_events` data) as one more segment — refreshes every frame.
**Step 3:** Footer keys hint: `Alt+1 main · Alt+2 system · Alt+3 workers`.
**Step 4:** Verify: tmux run → `send-keys M-2` (tmux sends `\x1b2`) — page switches to system; `M-1` back; header shows the active page name.
**Step 5:** Commit: `git commit -m "ui(v1): Alt+1..3 page switching (main/system/workers) + dynamic header"`

### Task 5: SYSTEM page

**Objective:** Everything "system state" in one dedicated page (it was squeezed into HER STATE).

**Files:**
- Modify: `engines/voice/voice_tui.py` (`build_system_page`, panels `make_sys_alerts`, `make_sys_vitals`)

**Step 1:** Layout: 2 columns. Left: `make_vram_bar()` + `make_services()`. Right column:
```python
def make_sys_alerts():
    """Live system alerts from /sysmon — what SystemMonitor is worried about."""
    d = curl_json("http://127.0.0.1:8760/sysmon") or {}
    alerts = d.get("alerts") or []
    snap = d.get("snapshot") or {}
    content = Text()
    content.append("  disk ", style=C_DIM); content.append(f"{snap.get('disk_pct',0):.0f}%", style=C_HEALTHY if snap.get('disk_pct',0) < 85 else C_FAILED)
    content.append(" · RAM ", style=C_DIM); content.append(f"{snap.get('ram_pct',0):.0f}%", style=C_HEALTHY if snap.get('ram_pct',0) < 85 else C_WAITING)
    content.append(" · swap ", style=C_DIM); content.append(f"{snap.get('swap_pct',0):.0f}%", style=C_DIM)
    content.append("\n  load ", style=C_DIM); content.append(f"{snap.get('load',0):.1f}", style=C_DIM)
    content.append(f" · VRAM {snap.get('vram_used',0)}/{6144}MB\n", style=C_DIM)
    if alerts:
        content.append("\n", style="")
        for a in alerts[:4]:
            lvl = a.get("level", "")
            col = C_FAILED if lvl == "crit" else C_WAITING
            content.append(f"  ▲ {a.get('key','?')}: {a.get('msg', a.get('detail',''))[:40]}\n", style=col)
    else:
        content.append("\n  ✓ no alerts", style=C_HEALTHY)
    return Panel(content, title="[bold]SYSTEM ALERTS[/]", border_style=C_HEALTHY, box=box.ROUNDED)
```
+ `make_sys_vitals()` — vitality (from /body), heart (`/heartbeat` beats count), engine uptime, mic device, all in one panel titled `ORGANISM`.
**Step 2:** Also move `make_her_mind()` here (full width — it gets 3+ lines properly) AND keep a 1-line compact version on main page.
**Step 3:** Verify: Alt+2 page shows ALERTS with the live crit alert, ORGANISM with vitality 100, full HER MIND wrapped.
**Step 4:** Commit: `git commit -m "ui(v1): SYSTEM page — alerts, organism vitals, full-width HER MIND"`

### Task 6: WORKERS page

**Objective:** The 26 Pocket voice workers — grouped by supervisor with roles.

**Files:**
- Modify: `engines/voice/voice_tui.py` (`build_workers_page`, `make_workers()`); Read: `~/.hermes/moonlight-tts/voices.yaml`

**Step 1:**
```python
def _load_workers():
    """Read the workers registry (persona.py needs the venv; parse yaml directly)."""
    try:
        import yaml
        with open(os.path.expanduser("~/.hermes/moonlight-tts/voices.yaml")) as f:
            return (yaml.safe_load(f) or {}).get("workers", {}) or {}
    except Exception:
        return {}

def make_workers():
    workers = _load_workers()
    avail = curl_json("http://127.0.0.1:9881/health") or {}
    avail_voices = set(avail.get("voices", []))
    content = Text()
    sup_col = {"moonlight": C_MOONLIGHT, "zero_two": C_ZERO_TWO, "mi": C_WAITING}
    for sup in ("moonlight", "zero_two", "mi"):
        staff = {k: v for k, v in workers.items() if v.get("supervisor") == sup}
        if not staff:
            continue
        content.append(f"\n  {sup.upper()}'S STAFF ({len(staff)})\n", style=f"bold {sup_col.get(sup, C_DIM)}")
        for name, w in list(staff.items())[:14]:
            online = w.get("pocket_voice", "") in avail_voices
            content.append(f"  {'●' if online else '○'} ", style=C_HEALTHY if online else C_DIM)
            content.append(f"{name:<15}", style="white")
            content.append(f"{w.get('role','')[:38]}\n", style=C_DIM)
    return Panel(content, title=f"[bold]WORKERS — {len(workers)} voices[/]", border_style=C_ACCENT, box=box.ROUNDED)
```
Layout: single column, full width (the registry scrolls by nature of Rich cropping; workers page is the place to be long).
**Step 2:** Verify: Alt+3 shows `MOONLIGHT'S STAFF (14)` cyan header + names+roles, `ZERO_TWO'S STAFF (11)` pink, `MI'S STAFF (1)`; ● online dots for all (adapter lists all).
**Step 3:** Commit: `git commit -m "ui(v1): WORKERS page — 26 Pocket staff grouped by supervisor, online state"`

### Task 7: Persona cross-awareness system prompts

**Objective:** Moonlight, Zero Two, and mi KNOW about each other and their staff; workers get role prompts generated from the registry.

**Files:**
- Modify: `engines/voice/voice_loop.py:130-170` (PERSONA_PROMPTS)

**Step 1:** Append a shared block to each persona prompt (complete code — add after the existing string content of each):
```python
SHARED_AWARENESS = (
    "\n\nYou are part of the Starlight household: your sister personas are "
    "Moonlight (calm, cyan, Qiqi voice), Zero Two (playful, pink, calls the "
    "user 'darling', Hu Tao voice) and Mi (cheerful, Hu Tao voice). You each "
    "have your own personality but you are aware of each other and can mention "
    "each other naturally when relevant. You also have a staff of Pocket-voice "
    "workers (e.g. cosette reads stories, jean narrates news, paul does weather, "
    "eponine jokes, lola is Mi's fallback) — you may delegate a task to a "
    "worker by suggesting it (e.g. 'paul can give you the forecast'). "
    "The user, Starlight, is your creator."
)
```
Then `PERSONA_PROMPTS["moonlight"] = ( ...existing... + SHARED_AWARENESS )` (same for zero_two, mi).
**Step 2:** Worker delegation support (additive, voice_loop.py near persona routing):
```python
def worker_prompt(worker: str) -> str:
    """System prompt for a Pocket worker — knows its supervisor + role."""
    w = _load_workers_cfg(worker)   # read voices.yaml workers[worker]
    if not w:
        return PERSONA_PROMPTS["moonlight"]
    sup = w.get("supervisor", "moonlight")
    return (
        f"You are {worker.replace('_',' ').title()}, a Pocket-voice worker in the Starlight "
        f"household under supervisor {sup}. Your role: {w.get('role','')}. "
        "You know the personas Moonlight, Zero Two and Mi, and the other workers. "
        "Stay in character, be brief (1-3 sentences), English only."
        + SHARED_AWARENESS
    )
```
**Step 3:** Restart voice loop. Verify: `starlight chat "who else lives with you?"` as moonlight — reply mentions Zero Two / Mi / workers. `curl -s 'localhost:8760/config'` still fine.
**Step 4:** Commit: `git commit -m "feat(persona): cross-aware prompts — personas know each other + worker delegation prompts"`

### Task 8: Full regression + push

**Step 1:** Regression (all pass):
```bash
python3 -c "import ast; ast.parse(open('engines/voice/voice_tui.py').read()); ast.parse(open('engines/voice/main.py').read()); ast.parse(open('engines/voice/voice_loop.py').read()); print('SYNTAX OK')"
tmux run 20s: login gate → wrong pass denied → 'starlight' → intro → dashboard
M-2 → SYSTEM page (alerts + organism + full HER MIND); M-3 → WORKERS page (26 staff); M-1 back
long chat reply: LAST TURN wrapped ≥2 lines, no mid-word cut (verify len > 80 via curl)
typing: buffer visible within one frame; arrow palette still clean (re-run ^B repro)
starlight chat cross-awareness reply mentions Zero Two/mi/workers
v2 import OK; voice loop active; /last_result response len > 80
```
**Step 2:** Commit + push `git push origin master:main`.

---

## Risks & tradeoffs

- `/last_result` 600-char cap: EVENT_LOG is a deque in memory — larger entries are fine; but /events consumers (HUD) see bigger payloads — acceptable.
- Login gate adds friction every launch — match Starlight's ask (it's a feature he wants); password is a fixed string in code (fine — this is a local terminal toy gate, not security).
- Alt+N detection: tmux sends `\x1bN`; kitty may differ (`\x1bN` too in most modes) — verify with the probe harness from the previous session; fallback: palette gets a "page" section too.
- 12fps default refresh doubles HTTP polls — the voice loop serves these locally in ms; acceptable on localhost (v2 already did 7fps with more panels).
- yaml import: PyYAML is in the moonlight venv (voice_tui runs on system/Hermes venv — CHECK `python3 -c "import yaml"`; if missing, parse the workers block with a tiny regex fallback or read via /whoami-style endpoint instead).
- Do NOT touch voice_tui_v2.py.

## Open questions

- Should the intro auto-play TTS (Qiqi says "welcome back")? — deferred, needs voice-loop /say wiring from UI (YAGNI until asked).
- Heartbeat endpoint returns empty beats — ORGANISM shows heart as `—` until the loop populates it (honest display).
