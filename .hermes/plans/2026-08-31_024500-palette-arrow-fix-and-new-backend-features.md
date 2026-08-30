# Fix Palette Arrow Keys + Wire New Backend Features into v1 Voice UI

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Kill the `^B` junk-in-textbox bug when using arrow keys in the Ctrl+P palette, and surface the voice-loop backend's newest live capabilities (thinking, predictions, vitality, identity) in the v1 STARLIGHT VOICE LIVE dashboard.

**Architecture:** The palette input handler receives ONE char at a time from the raw-mode thread; arrow keys arrive as 3-byte escape sequences (`ESC [ A` / `ESC [ B`). The current handler matches single chars only, so the first byte (`ESC`) closes the palette and the leftover `[`/`B` bytes leak into the CHAT buffer. Fix = escape-aware reading that consumes the whole sequence and distinguishes bare ESC (close) from arrows (navigate). New features are read-only panels polling existing endpoints on :8760.

**Tech Stack:** Python 3.11, Rich, termios raw-mode I/O, HTTP polling (:8760), tmux for verification.

---

## Deep-research findings (verified live 2026-08-31)

**The ^B bug (exact mechanics):** `_input_thread` (voice_tui.py:447-478) reads 1 char/iteration. In palette mode it calls `_palette_key(ch, fd)` (line 615) whose branches test `ch in ("\x1b[A",)` — a 3-char string that a 1-char read can NEVER match. Actual behavior on Down-arrow: byte 1 `\x1b` → matched by `elif ch in ("\x1b", "q")` → palette CLOSES; bytes 2-3 (`[`, `B`) → next loop iterations, mode is now "dash", `ch >= " "` → appended to `CHAT["buffer"]` → junk `[B` (rendered `^B`-ish) in the type box. Dash mode itself is safe (`\x1b` → `_drain_escape`).

**New backend surface (recent commits to engines/voice/main.py, all verified live via curl):**
- `GET /thinking` → `{active: bool, persona, text, last_text, turns}` — live reasoning buffer (commit 1d99797, was built for a TUI that never got it)
- `GET /predict` → `{predictions: [{topic, intent, suggestion, reason, score}]}` — anticipation engine, e.g. `("music", "spotify_play", "Want me to put on some music?", 8.5)`
- `GET /body` → `{vitality: 100, cells: {alive: [17 modules...]}}` — organism self-model
- `GET /whoami` → `{speaker: "starlight", is_starlight: true}` — identity verification (devotion guard, commit 1575223)
- Persona registry (voices.yaml, commit c40ebeb), `/mic` GET device state, honest ASR latency (already used via /perf)

---

### Task 1: Escape-aware palette navigation (the ^B fix)

**Objective:** Arrow Up/Down navigate the palette; bare ESC closes it; zero bytes leak into the chat buffer.

**Files:**
- Modify: `engines/voice/voice_tui.py:615-631` (`_palette_key`)

**Step 1:** Replace `_palette_key` with escape-aware version (complete code):

```python
def _palette_key(ch, fd):
    """Handle a key while the palette is open.

    Arrow keys arrive as 3-byte escape sequences (ESC [ A / ESC [ B).
    We must consume the WHOLE sequence — if we treat the leading ESC as
    'close palette', the leftover [ / B bytes leak into the chat buffer
    (the '^B in the type box' bug). Bare ESC (no continuation bytes
    within 30ms) = user pressed Esc → close.
    """
    import select
    n = len(palette_items())
    if ch == "\x1b":
        # Peek: is there a continuation (arrow/CCSI) or is this bare ESC?
        r, _, _ = select.select([fd], [], [], 0.03)
        if r:
            b2 = os.read(fd, 1)
            if b2 == b"[":
                b3 = os.read(fd, 1)
                f = b3.decode("utf-8", "ignore")
                if f == "A":    # Up
                    UI_STATE["sel"] = max(0, UI_STATE["sel"] - 1)
                elif f == "B":  # Down
                    UI_STATE["sel"] = min(n - 1, UI_STATE["sel"] + 1)
                return
            # ESC O X (SS3 fn-keys) or unknown — drain the rest quietly
            while True:
                r, _, _ = select.select([fd], [], [], 0.02)
                if not r:
                    break
                os.read(fd, 1)
            return
        UI_STATE["mode"] = "dash"   # bare ESC → close palette
        return
    if ch == "k":
        UI_STATE["sel"] = max(0, UI_STATE["sel"] - 1)
    elif ch == "j":
        UI_STATE["sel"] = min(n - 1, UI_STATE["sel"] + 1)
    elif ch == "q":
        UI_STATE["mode"] = "dash"
    elif ch in ("\r", "\n", " "):
        do_palette_action("toggle")
    elif ch == "\t":
        do_palette_action("cycle")
```

**Step 2:** Also harden the dash-mode path: when palette closes via ESC mid-sequence nothing leaks (handled above), but add the same protection for the C-p close path — clear the chat buffer on palette open, in `_input_thread`'s Ctrl+P branch add `CHAT["buffer"] = ""` after `UI_STATE["sel"] = 0`.

**Step 3:** Verify (the exact repro):
```bash
cd ~/Projects/starlight
python3 -c "import ast; ast.parse(open('engines/voice/voice_tui.py').read()); print('SYNTAX OK')"
tmux new-session -d -s fix -x 150 -y 45 'python3 engines/voice/voice_tui.py'
sleep 6
tmux send-keys -t fix C-p        # open palette
sleep 1
tmux send-keys -t fix Down Down  # REAL arrow keys
sleep 1
tmux capture-pane -t fix -p | grep -c "●"          # selection moved (row 3 now ●)
tmux send-keys -t fix Up
sleep 1
tmux send-keys -t fix Escape     # close
sleep 1
tmux send-keys -t fix 'x'        # type one clean char
sleep 1
tmux capture-pane -t fix -p | grep "TYPE TO TALK" -A1
# EXPECT the input line shows exactly 'x▌' — NO ^[, [B, or ^B junk
tmux kill-session -t fix
```

**Step 4:** Commit: `git commit -m "fix(ui): escape-aware palette nav — arrow keys no longer leak ESC bytes into the chat buffer"`

### Task 2: HER MIND panel (live reasoning from /thinking)

**Objective:** Show what she's thinking in real time — cyan italic strip under EVENT BUS.

**Files:**
- Modify: `engines/voice/voice_tui.py` (add `make_her_mind()`; right column split in `build_dashboard()`)

**Step 1:** Panel (complete code):
```python
def make_her_mind():
    """Live reasoning buffer — what she's thinking right now."""
    d = curl_json("http://127.0.0.1:8760/thinking")
    content = Text()
    if d and d.get("active") and d.get("text"):
        content.append(f"  {d['text'][:44]}", style=f"italic {C_ACCENT}")
    elif d and d.get("last_text"):
        content.append(f"  {d['last_text'][:44]}", style=C_DIM)
    else:
        content.append("  (quiet)", style=C_DIM)
    return Panel(content, title="[bold]HER MIND[/]", border_style=C_ACCENT, box=box.ROUNDED)
```

**Step 2:** In `build_dashboard()`, right column becomes:
```python
    layout["right"].split_column(
        Layout(make_events(), name="events"),
        Layout(make_her_mind(), name="her_mind"),
    )
```

**Step 3:** Verify: tmux 8s run → capture shows `HER MIND` title with the last thinking text (live: "There's literally no content above to think about." or quieter text).

**Step 4:** Commit: `git commit -m "ui(v1): HER MIND panel — live reasoning from /thinking"`

### Task 3: Identity + vitality lines (who she is, how alive she is)

**Objective:** Header shows 🔒 when Starlight is verified; LLM MODE panel shows her vitality.

**Files:**
- Modify: `engines/voice/voice_tui.py` (`make_header` ~line 447, `make_llm_mode`)

**Step 1:** In `make_header`, after the clock append:
```python
    who = curl_json("http://127.0.0.1:8760/whoami")
    if who and who.get("is_starlight"):
        title.append("  │  ", style=C_DIM)
        title.append("🔒 Starlight", style=f"bold {C_HEALTHY}")
```
**Step 2:** In `make_llm_mode`, at the end before Panel return:
```python
    body = curl_json("http://127.0.0.1:8760/body")
    if body:
        alive = len((body.get("cells") or {}).get("alive", []))
        content.append("\n\n")
        content.append("  ❤ vitality ", style=C_DIM)
        content.append(f"{body.get('vitality', 0)}", style=f"bold {C_HEALTHY}")
        content.append(f" · {alive} cells", style=C_DIM)
```
Rename that panel title to `"HER STATE"` (it's no longer just LLM mode).

**Step 3:** Verify: capture shows `🔒 Starlight` in header + `❤ vitality 100 · 17 cells`.

**Step 4:** Commit: `git commit -m "ui(v1): identity lock + vitality — /whoami + /body surfaced"`

### Task 4: NEXT suggestion line (anticipation from /predict)

**Objective:** Her top prediction as a subtle suggestion under LAST TURN.

**Files:**
- Modify: `engines/voice/voice_tui.py` (`make_last_turn`)

**Step 1:** At the end of `make_last_turn` content, before return:
```python
    pred = curl_json("http://127.0.0.1:8760/predict")
    p = (pred or {}).get("predictions") or []
    if p:
        top = p[0]
        content.append(f"\n  ▶ next: {top.get('suggestion', '')[:40]}", style=f"dim {C_MOONLIGHT}")
```

**Step 2:** Verify: capture shows `▶ next: Want me to put on some music?` (live prediction).

**Step 3:** Commit: `git commit -m "ui(v1): NEXT suggestion — /predict anticipation line"`

### Task 5: Full regression + push

**Objective:** Prove everything together; ship.

**Step 1:** Regression (all must pass):
```bash
# 1. Syntax + v2 fallback
python3 -c "import ast; ast.parse(open('engines/voice/voice_tui.py').read()); print('OK')"
python3 -c "from engines.voice.voice_tui_v2 import main; print('v2 OK')"
# 2. 15s live run — all panels, no traceback
tmux new-session -d -s r2 -x 150 -y 45 'python3 engines/voice/voice_tui.py'; sleep 12
tmux capture-pane -t r2 -p > /tmp/reg.txt
grep -c "HER MIND\|TYPE TO TALK\|MEMORY\|LAST TURN" /tmp/reg.txt   # expect ≥4
grep -c "🔒 Starlight" /tmp/reg.txt                                # expect 1
grep "vitality" /tmp/reg.txt                                       # expect line
# 3. Arrow-key fix holds (Task 1 repro, buffer clean)
# 4. Palette toggle still real: C-p → Enter on Wake → curl config flips
# 5. Stack healthy
curl -s localhost:8760/health && systemctl --user is-active parakeet-asr starlight-voice-loop moonlight-tts
tmux kill-session -t r2
```

**Step 2:** Push: `git push origin master:main`

### Task 6: Fix stale LLM labels — new main uses Qwen3.5-0.8B (user-confirmed check)

**Objective:** The UI and CLI call the local LLM three different stale names; make them all tell the truth: **Qwen3.5-0.8B** (llama.cpp :8081, short-turn fast path, offline fallback).

**Files:**
- Modify: `engines/voice/voice_tui.py` `make_llm_mode()` mode_info dict (lines ~745-755)
- Modify: `cli/switchboard.py:122` starlight-llm description
- Modify: `engines/voice/voice_tui.py` SERVICES table LLM row (grep "LLM MiniCPM5")

**Step 1:** In `make_llm_mode` replace the mode_info dict:
```python
    mode_info = {
        "both": ("CLOUD + LOCAL", C_MOONLIGHT, "OmniRouter primary · Qwen3.5-0.8B fallback"),
        "local": ("LOCAL ONLY", C_HEALTHY, "Qwen3.5-0.8B GPU · ~100ms short turns · zero cloud"),
        "omni": ("CLOUD ONLY", C_ACCENT, "OmniRouter, smart, zero VRAM"),
    }
```

**Step 2:** switchboard.py:122 description → `"Qwen3.5-0.8B LLM Server (llama.cpp :8081, short-turn fast path + offline fallback)"`.

**Step 3:** SERVICES table row: `("starlight-llm", "LLM Qwen3.5-0.8B", "8081")` (verify actual tuple format in the services list, grep first).

**Step 4:** Verify: tmux run → LLM MODE shows `Qwen3.5-0.8B` in all three modes' descriptions; SERVICES row label updated; `starlight status | grep -i llm` shows the new description.

**Step 5:** Commit: `git commit -m "fix(ui): LLM labels — Qwen3.5-0.8B is the local model (was MiniCPM5/Qwen2.5 stale names)"`

**Bonus (optional, ask Starlight):** MiniCPM5-1B gguf (780MB) in /opt/starlight-venvs/models/ is now orphaned — no service loads it. Offer deletion to free space; do NOT delete without confirmation.

---

## Risks & tradeoffs

- The 30ms peek timeout on ESC: slower terminals could misread a fast bare-ESC as nothing (harmless — palette just stays open; user presses again). Arrow keys always deliver within 30ms locally.
- `/thinking` polls at dashboard refresh (300ms default) — the endpoint is a cheap dict read server-side; no perf concern.
- Panel count is growing — right column now events+mind; on short terminals Rich shrinks gracefully (verified behavior in prior runs), and the palette scroll-window already handles overflow.
- Do NOT touch `voice_tui_v2.py` (frozen fallback).

## Open questions

- None blocking. (Deferred: `/aware` full self-report — worth its own panel later; `/heartbeat` is currently empty/unused by the loop.)
