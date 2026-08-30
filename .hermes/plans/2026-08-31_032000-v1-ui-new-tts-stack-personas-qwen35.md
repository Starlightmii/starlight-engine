# v1 Voice UI Update — New TTS Stack, Persona Registry, Qwen3.5 LLM + Arrow-Key Fix

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Bring the v1 STARLIGHT VOICE LIVE dashboard up to date with everything that changed on main: the new 2-engine TTS stack (GPT-SoVITS primary + Pocket TTS persona-aware fallback), the 3-persona registry (moonlight/mi/zero_two), the mi persona, Qwen3.5-0.8B as the local LLM, plus the arrow-key `^B` leak fix and the new live endpoints (/thinking, /predict, /body, /whoami).

**Architecture:** The v1 UI (`engines/voice/voice_tui.py`, Rich dashboard) polls systemd + HTTP each refresh. Every update here is either (a) correcting stale labels/service names so panels show the REAL stack, (b) new panels/lines reading new endpoints, or (c) fixing the palette escape-key handling. Backend untouched — it already ships everything (README + engine_config.yaml + voices.yaml verified).

**Tech Stack:** Python 3.11, Rich, termios raw-mode, HTTP polling (:8760/:9880/:9881/:9890), systemd --user, tmux verification.

---

## Deep-research findings (README + git d391983/c40ebeb + live services, verified 2026-08-31)

**New TTS stack (engine_config.yaml, "TWO engines only"):**
- `:9880` GPT-SoVITS primary (moonlight-tts.service) — trained qiqi + mi(Hu Tao); zero_two borrows mi engine
- `:9890` Pocket TTS (pocket-tts.service, quantized CPU, 26 built-in + cloning) — **LIVE now**
- `:9881` pocket-persona-adapter.service — persona-aware fallback for the voice loop — **LIVE now**
- `voice_loop._pocket_emergency()`: if :9880 dies → speaks via :9881 adapter, same personas, zero code changes
- **Kokoro RETIRED** (superseded by Pocket); OmniVoice RETIRED (archived to HF)

**Persona registry (voices.yaml — source of truth):** THREE personas now — moonlight (qiqi), **mi** (NEW: Hu Tao voice, cheerful/chaotic style, English-only prompt, pocket fallback=builtin `lola`), zero_two (borrows mi engine, pocket fallback=real Zero Two ref clip). Wake models: moonlight_v2, zero_two_v1 (no mi wakeword yet).

**Local LLM (confirmed by Starlight):** Qwen3.5-0.8B-Q4_K_M on :8081 (llama.cpp), short-turn fast path + offline fallback. UI/CLI labels still say MiniCPM5/Qwen2.5 — wrong.

**New endpoints (live-verified):** /thinking (live reasoning), /predict (scored suggestions e.g. music 8.5), /body (vitality 100, 17 cells), /whoami (is_starlight identity).

**^B bug mechanics:** palette handler reads 1 char; Down-arrow = 3 bytes `ESC [ B`; the ESC byte matches the "close" branch → palette closes → leftover `[`/`B` append to CHAT buffer → junk.

**Current v1 stale bits (verified in code):** SERVICES table row `("kokoro-tts", "TTS Kokoro Fast", "9881")` + pipeline `tts_f = is_active("kokoro-tts")` (dead service — Kokoro retired, inactive); LLM MODE says MiniCPM5; LLM row in SERVICES says MiniCPM5; switchboard says Qwen2.5-3B; v1 has no TTS VOICES panel (v2 has one); wake panel shows only 2 wake words (correct today — mi has no wakeword model).

---

### Task 1: Escape-aware palette navigation (the ^B fix)

**Objective:** Arrow Up/Down navigate the palette; bare ESC closes it; zero bytes leak into the chat buffer.

**Files:**
- Modify: `engines/voice/voice_tui.py:615-631` (`_palette_key`)

**Step 1:** Replace `_palette_key` completely:

```python
def _palette_key(ch, fd):
    """Handle a key while the palette is open.

    Arrows arrive as 3-byte sequences (ESC [ A / ESC [ B). Consume the
    WHOLE sequence — treating the leading ESC as 'close' leaks the
    leftover [ / B bytes into the chat buffer (the '^B' bug). Bare ESC
    (no continuation within 30ms) = user pressed Esc → close.
    """
    import select
    n = len(palette_items())
    if ch == "\x1b":
        r, _, _ = select.select([fd], [], [], 0.03)
        if r:
            b2 = os.read(fd, 1)
            if b2 == b"[":
                b3 = os.read(fd, 1)
                f = b3.decode("utf-8", "ignore")
                if f == "A":
                    UI_STATE["sel"] = max(0, UI_STATE["sel"] - 1)
                elif f == "B":
                    UI_STATE["sel"] = min(n - 1, UI_STATE["sel"] + 1)
                return
            while True:  # unknown sequence — drain quietly
                r, _, _ = select.select([fd], [], [], 0.02)
                if not r:
                    break
                os.read(fd, 1)
            return
        UI_STATE["mode"] = "dash"  # bare ESC → close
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

**Step 2:** In `_input_thread`'s Ctrl+P branch add `CHAT["buffer"] = ""` (clear any half-typed text when the palette opens).

**Step 3:** Verify (exact repro):
```bash
python3 -c "import ast; ast.parse(open('engines/voice/voice_tui.py').read()); print('SYNTAX OK')"
tmux new-session -d -s fx -x 150 -y 45 'cd /home/starlight/Projects/starlight && python3 engines/voice/voice_tui.py'
sleep 6; tmux send-keys -t fx C-p; sleep 1
tmux send-keys -t fx Down Down; sleep 1
tmux capture-pane -t fx -p | grep "●" | head -2      # ● on row 3 (moved)
tmux send-keys -t fx Up; sleep 0.5
tmux send-keys -t fx Escape; sleep 1
tmux send-keys -t fx 'x'; sleep 1
tmux capture-pane -t fx -p | grep -A1 "TYPE TO TALK" # input line = exactly 'x▌' — NO [B/^B
tmux kill-session -t fx
```

**Step 4:** Commit: `git commit -m "fix(ui): escape-aware palette nav — arrow keys no longer leak into chat buffer"`

### Task 2: SERVICES table — new TTS stack truth

**Objective:** Show the real 2-engine TTS stack + Pocket adapter; drop retired Kokoro.

**Files:**
- Modify: `engines/voice/voice_tui.py:244` (services list), `:732` (pipeline `tts_f`)

**Step 1:** Replace the Kokoro row with the real stack:
```python
        ("moonlight-tts", "TTS GPT-SoVITS", "9880"),
        ("pocket-persona-adapter", "TTS Pocket Adapter", "9881"),
        ("pocket-tts", "TTS Pocket (CPU fb)", "9890"),
```
(delete the kokoro-tts row entirely)

**Step 2:** Pipeline flow: `tts_f = is_active("kokoro-tts")` → `tts_fb = is_active("pocket-tts") and is_active("pocket-persona-adapter")`; stage condition `tts_q or tts_f` → `tts_q or tts_fb`; SPEAK stays. Also update the chips line so TTS shows `●` when either primary or fallback is live, and dim only when BOTH are down (honest resilience display).

**Step 3:** Verify: tmux run → SERVICES shows `TTS GPT-SoVITS ● RUNNING`, `TTS Pocket Adapter ● RUNNING`, `TTS Pocket (CPU fb) ● RUNNING`, no Kokoro row; PIPELINE TTS chip lit (GPT-SoVITS active).

**Step 4:** Commit: `git commit -m "ui(v1): SERVICES reflect 2-engine TTS stack — Pocket adapter + engine, Kokoro retired"`

### Task 3: TTS VOICES panel (from v2) — 3-persona registry

**Objective:** v2 has a TTS VOICES panel; port a v1-styled version showing the persona registry with engine fallback states.

**Files:**
- Modify: `engines/voice/voice_tui.py` (new `make_tts_panel()`; layout: right column = events, her_mind → put TTS panel under MEMORY in left column)

**Step 1:** Panel (reads :9880/health for loaded voices + engine_config knowledge):
```python
def make_tts_panel():
    """Persona voice registry — who speaks, on which engine, fallback state."""
    h = curl_json("http://127.0.0.1:9880/health") or {}
    loaded = h.get("voices_loaded", [])
    pocket = is_active("pocket-tts") and is_active("pocket-persona-adapter")
    content = Text()
    rows = [
        ("🌙 moonlight", "qiqi", C_MOONLIGHT),
        ("🩷 zero_two", "mi* (borrowed)", C_ZERO_TWO),
        ("✨ mi", "mi (Hu Tao)", C_WAITING),
    ]
    for name, voice, col in rows:
        content.append(f"  {name}", style=col)
        state = "resident" if voice.split()[0] in loaded or (name.startswith("🩷") and "mi" in loaded) else "—"
        content.append(f"  {voice:<14}", style=C_DIM)
        content.append(f"{state}\n", style=C_HEALTHY if state == "resident" else C_DIM)
    content.append("  fallback ", style=C_DIM)
    content.append("Pocket TTS ✓\n" if pocket else "Pocket TTS ✗\n",
                   style=C_HEALTHY if pocket else C_FAILED)
    return Panel(content, title="[bold]TTS VOICES[/]", border_style=C_ZERO_TWO, box=box.ROUNDED)
```

**Step 2:** Layout: left column = vram, memory, tts_voices, services (4 panels; Rich auto-sizes — verify 150x45 fits; if tight, put tts_voices under events in the right column instead).

**Step 3:** Verify: capture shows TTS VOICES with qiqi+mi resident, `* mi borrowed` note for zero_two, `fallback Pocket TTS ✓`.

**Step 4:** Commit: `git commit -m "ui(v1): TTS VOICES panel — 3-persona registry + Pocket fallback state"`

### Task 4: LLM truth — Qwen3.5-0.8B everywhere

**Objective:** Kill the three stale names; UI + CLI say Qwen3.5-0.8B.

**Files:**
- Modify: `engines/voice/voice_tui.py` `make_llm_mode()` (~745) + SERVICES LLM row (~246)
- Modify: `cli/switchboard.py:122` description

**Step 1:** mode_info dict:
```python
    mode_info = {
        "both": ("CLOUD + LOCAL", C_MOONLIGHT, "OmniRouter primary · Qwen3.5-0.8B fallback"),
        "local": ("LOCAL ONLY", C_HEALTHY, "Qwen3.5-0.8B GPU · ~100ms short turns · zero cloud"),
        "omni": ("CLOUD ONLY", C_ACCENT, "OmniRouter, smart, zero VRAM"),
    }
```
**Step 2:** SERVICES row → `("starlight-llm", "LLM Qwen3.5-0.8B", "8081")`; switchboard:122 → `"Qwen3.5-0.8B LLM Server (llama.cpp :8081, short-turn fast path + offline fallback)"`.
**Step 3:** Verify: capture shows Qwen3.5-0.8B in LLM MODE + SERVICES; `starlight status` grep shows new desc.
**Step 4:** Commit: `git commit -m "fix(ui): LLM labels — Qwen3.5-0.8B (stale MiniCPM5/Qwen2.5 names)"`

### Task 5: New-endpoint panels — HER MIND, identity, vitality, next suggestion

**Objective:** Surface /thinking, /whoami, /body, /predict.

**Files:**
- Modify: `engines/voice/voice_tui.py` (make_her_mind; header lock in make_header; vitality in make_llm_mode → retitle "HER STATE"; predict line in make_last_turn)

**Step 1:** `make_her_mind()`:
```python
def make_her_mind():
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
**Step 2:** Header (make_header, after clock):
```python
    who = curl_json("http://127.0.0.1:8760/whoami")
    if who and who.get("is_starlight"):
        title.append("  │  ", style=C_DIM)
        title.append("🔒 Starlight", style=f"bold {C_HEALTHY}")
```
**Step 3:** make_llm_mode end (retitle Panel to "HER STATE"):
```python
    body = curl_json("http://127.0.0.1:8760/body")
    if body:
        alive = len((body.get("cells") or {}).get("alive", []))
        content.append("\n\n  ❤ vitality ", style=C_DIM)
        content.append(f"{body.get('vitality', 0)}", style=f"bold {C_HEALTHY}")
        content.append(f" · {alive} cells", style=C_DIM)
```
**Step 4:** make_last_turn end:
```python
    pred = curl_json("http://127.0.0.1:8760/predict")
    p = (pred or {}).get("predictions") or []
    if p:
        top = p[0]
        content.append(f"\n  ▶ next: {top.get('suggestion', '')[:40]}", style=f"dim {C_MOONLIGHT}")
```
**Step 5:** Layout: right column = events + her_mind.
**Step 6:** Verify: capture shows `HER MIND`, `🔒 Starlight`, `❤ vitality 100 · 17 cells`, `▶ next: …` suggestion.
**Step 7:** Commit: `git commit -m "ui(v1): HER MIND + identity lock + vitality + next-suggestion panels"`

### Task 6: Palette — add Pocket fallback toggle + full regression + push

**Objective:** Palette covers the new stack too; prove everything; ship.

**Files:**
- Modify: `engines/voice/voice_tui.py` (palette_items + do_palette_action), `cli/switchboard.py` (help text)

**Step 1:** Add to palette_items (PIPELINE section):
```python
        ("PIPELINE", "Pocket fallback", "on" if is_active("pocket-tts") else "off", "toggle", "pocket"),
```
And in do_palette_action:
```python
        elif key == "pocket":
            on = val != "on"
            subprocess.run(["systemctl", "--user", "start" if on else "stop",
                            "pocket-tts", "pocket-persona-adapter"], capture_output=True)
            _ack(f"pocket fallback {'on' if on else 'off'} ✓")
```
**Step 2:** Switchboard help: `voice ui — v1 dashboard (Ctrl+P palette · type-to-talk)`.
**Step 3:** Full regression (all must pass):
```bash
python3 -c "import ast; ast.parse(open('engines/voice/voice_tui.py').read()); print('OK')"
python3 -c "from engines.voice.voice_tui_v2 import main; print('v2 OK')"
tmux new-session -d -s rg -x 150 -y 45 'cd /home/starlight/Projects/starlight && python3 engines/voice/voice_tui.py'
sleep 12; tmux capture-pane -t rg -p > /tmp/reg.txt
grep -c "HER MIND\|TTS VOICES\|MEMORY\|TYPE TO TALK" /tmp/reg.txt   # ≥4
grep -c "🔒 Starlight" /tmp/reg.txt                                  # 1
grep "vitality" /tmp/reg.txt && grep "Qwen3.5" /tmp/reg.txt          # both present
grep -c "Kokoro" /tmp/reg.txt                                        # 0 (retired)
# arrow repro clean (Task 1 steps), palette wake toggle real (curl config flips)
curl -s localhost:8760/health && systemctl --user is-active parakeet-asr starlight-voice-loop moonlight-tts pocket-tts pocket-persona-adapter
tmux kill-session -t rg
```
**Step 4:** Push: `git push origin master:main`

---

## Risks & tradeoffs

- Left column gains TTS VOICES (4 stacked panels) — verify fit at 150x45; fallback: move to right column under events.
- Palette `pocket` toggle starts/stops 2 units — stopping the fallback is safe (GPT-SoVITS primary unaffected).
- `make_tts_panel` "borrowed" logic is display-only; the truth lives in voices.yaml (do not re-implement registry logic — read labels only).
- `/predict` suggestion line is dim — keep it subtle (YAGNI on a full panel until asked).
- ESC 30ms peek: a very slow terminal could misread bare ESC (harmless: palette stays open).
- Do NOT touch voice_tui_v2.py (frozen fallback).

## Open questions

- Mi wakeword model doesn't exist yet (voices.yaml notes it) — MIC & WAKE panel stays 2-word; noted, not blocking.
- MiniCPM5-1B gguf (780MB) is orphaned — offer Starlight deletion separately (not in this plan's scope).
