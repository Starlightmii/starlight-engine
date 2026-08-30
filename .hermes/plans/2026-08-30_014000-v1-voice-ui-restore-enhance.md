# V1 Voice UI Restoration & Enhancement Plan

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Restore the original v1 "STARLIGHT VOICE LIVE" dashboard (commit `09372c1`) as the primary `starlight voice ui`, then enhance it one panel at a time — keeping the v1 aesthetic (purple/pink persona palette, pipeline chips, clean 3-column layout) while wiring in the best live endpoints that exist today.

**Architecture:** The v1 UI is a single-file Rich dashboard (`engines/voice/voice_tui.py`, 507 lines) that polls systemd + HTTP endpoints every 300ms and renders a `Layout` of panels. Enhancements = new `make_*` panel functions + layout slots, plus one bug-fix pass to purge the dead `starlight-asr` service name from 7 backend files (real bug: `voice gpu on` can't start ASR, sysmon reports ASR down).

**Tech Stack:** Python 3.11, Rich (Console/Layout/Panel/Live), systemd --user, HTTP polling (:8760/:8766/:8771/:20128).

---

## Deep-research findings (verified live 2026-08-30)

**What v1 has today:** header (mode+clock), GPU/VRAM panel, SERVICES table, MIC & WAKE (dual score meters), PIPELINE FLOW (chips), LLM MODE, EVENT BUS, footer. Data from `/debug/wake`, `/stats`, `/metrics`, `systemctl`.

**Available endpoints v1 doesn't use yet (all live, tested):**
- `:8760/perf` — per-stage latency (asr_ms, llm ttft, tts 1st sentence, 1st audio out, total avg/best/worst)
- `:8760/last_result` — last transcript + response + persona
- `:8760/memory` — turns_per_persona, total_msgs, log_entries
- `:8760/agents` — live Hermes/Pi/Prime agent sessions
- `:8760/sysmon` — disk/ram/swap/load snapshot + alerts
- `:8760/chat` (POST) — type-to-talk
- `:8766/health` — ASR model/uptime
- LIVE ASR partials via WS :8765 (v2 has this as `make_live_asr`)

**Dead service-name bug (found during research):** `"starlight-asr"` still referenced in 7 files even though the unit was deleted:
- `engines/voice/realtime_voice.py:411,683,686,689` — **`voice gpu on/off` broken: can't start/stop ASR**
- `engines/voice/system_monitor.py:38` — sysmon reports ASR "inactive" (lies)
- `engines/voice/staros/data.py:26` — STARLIGHT OS services panel
- `engines/voice/crash_predict.py:248`
- `engines/voice/agent_bridge.py:176`
- `engines/voice/tool_engine.py:325`
- `engines/voice/voice_tui_v2.py:569` (v2 backup, low priority)

**v1 service labels already fixed:** parakeet-asr ✓ (commit 594ce63).

---

### Task 1: Purge dead `starlight-asr` name — fix `voice gpu on/off`

**Objective:** Make GPU load/unload commands control the real parakeet-asr unit.

**Files:**
- Modify: `engines/voice/realtime_voice.py:411,683,686,689`

**Step 1:** Replace all four occurrences:
```python
# line ~411 (GPU service list)
"parakeet-asr": {"desc": "Parakeet-Unified ASR (FP16, :8765)", ...}
# lines 683/686/689 (gpu on/off/status)
subprocess.run(["systemctl", "--user", "start", "parakeet-asr"], capture_output=True)
subprocess.run(["systemctl", "--user", "stop", "parakeet-asr"], capture_output=True)
r = subprocess.run(["systemctl", "--user", "is-active", "parakeet-asr"], ...)
```

**Step 2:** Verify:
```bash
systemctl --user stop parakeet-asr
cd ~/Projects/starlight && python3 main.py voice gpu on   # or: starlight voice gpu on
systemctl --user is-active parakeet-asr   # expect: active
```

**Step 3:** Commit: `git commit -m "fix(voice): gpu on/off controls parakeet-asr (dead starlight-asr name)"`

### Task 2: Purge dead name — sysmon/staros/crash_predict/agent_bridge/tool_engine

**Objective:** All health monitors see the true ASR state.

**Files:**
- Modify: `engines/voice/system_monitor.py:38`
- Modify: `engines/voice/staros/data.py:26`
- Modify: `engines/voice/crash_predict.py:248`
- Modify: `engines/voice/agent_bridge.py:176`
- Modify: `engines/voice/tool_engine.py:325`

**Step 1:** In each file replace `"starlight-asr"` → `"parakeet-asr"` (labels → "Parakeet-Unified ASR").

**Step 2:** Verify:
```bash
curl -s http://127.0.0.1:8760/sysmon | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['snapshot']['services'])"
# expect: {'starlight-voice-loop': 'active', 'parakeet-asr': 'active', 'moonlight-tts': 'active'}
```

**Step 3:** Commit: `git commit -m "fix(monitoring): starlight-asr → parakeet-asr across sysmon/staros/crash_predict/agent_bridge/tool_engine"`

### Task 3: V1 UI — PERF panel (per-stage latency)

**Objective:** Show live per-stage latency under PIPELINE FLOW (v1 style, no new columns).

**Files:**
- Modify: `engines/voice/voice_tui.py` (add `get_perf()` near line 133; add `make_perf_summary()`; extend `make_pipeline_flow()` to render latency line under the chips)

**Step 1:** Add data fetcher:
```python
def get_perf():
    return curl_json("http://127.0.0.1:8760/perf")
```

**Step 2:** In `make_pipeline_flow()` (line 349), after the chips line, append:
```python
perf = get_perf()
if perf and perf.get("avg_total_ms"):
    a = perf.get("avg_stage_ms", {})
    content.append("\n")
    content.append(f"   ASR {a.get('asr', 0):>5.0f}ms · LLM ttft {a.get('llm_ttft', 0):>5.0f}ms · "
                   f"TTS {a.get('tts_first_sentence', 0):>5.0f}ms · total {perf.get('avg_total_ms', 0):>5.0f}ms",
                   style=C_DIM)
else:
    content.append("\n")
    content.append("   Latency: no turns yet", style=C_DIM)
```

**Step 3:** Verify live:
```bash
tmux new-session -d -s v1 -x 150 -y 40 "python3 engines/voice/voice_tui.py"
sleep 6 && tmux capture-pane -t v1 -p | grep -A2 "PIPELINE"
# expect: latency line under chips showing ASR/LLM/TTS ms values
tmux kill-session -t v1
```

**Step 4:** Commit: `git commit -m "ui(v1): live per-stage latency line in PIPELINE FLOW panel"`

### Task 4: V1 UI — LAST TURN panel (transcript + response)

**Objective:** Show the last exchange (v1 aesthetic: simple, bordered, accent border).

**Files:**
- Modify: `engines/voice/voice_tui.py` (add `get_last_result()`; add `make_last_turn()`; layout: split center column — flow, mic, last turn, llm mode)

**Step 1:** Add fetcher + panel:
```python
def get_last_result():
    return curl_json("http://127.0.0.1:8760/last_result")

def make_last_turn():
    lr = get_last_result()
    content = Text()
    if lr and lr.get("transcript"):
        who = lr.get("persona", "moonlight")
        color = C_MOONLIGHT if who == "moonlight" else C_ZERO_TWO
        content.append(f"  you:  {lr['transcript'][:44]}\n", style=C_DIM)
        content.append(f"  her:  {lr.get('response', '')[:44]}", style=color)
    else:
        content.append("  (no turns yet — say 'moonlight')", style=C_DIM)
    return Panel(content, title="[bold]LAST TURN[/]", border_style=C_ACCENT, box=box.ROUNDED)
```

**Step 2:** In `build_dashboard()`, center column becomes: flow, mic, last_turn, llm_mode.

**Step 3:** Verify: speak a turn (or `starlight chat "hello"`), then:
```bash
tmux capture-pane → expect "you: hello" + "her: ..." rendered
```

**Step 4:** Commit: `git commit -m "ui(v1): LAST TURN panel — transcript + response from /last_result"`

### Task 5: V1 UI — MEMORY panel (persona context depth)

**Objective:** Show how much each persona remembers (the 24/24 context counter).

**Files:**
- Modify: `engines/voice/voice_tui.py` (add `get_memory()`; `make_memory()`; layout: left column split — vram, memory, services)

**Step 1:**
```python
def get_memory():
    return curl_json("http://127.0.0.1:8760/memory")

def make_memory():
    m = get_memory() or {}
    content = Text()
    mp = m.get("turns_per_persona", {})
    content.append("  🌙 moonlight  ", style=C_MOONLIGHT)
    content.append(f"{mp.get('moonlight', 0)} msgs in context\n", style=C_DIM)
    content.append("  🩷 zero_two   ", style=C_ZERO_TWO)
    content.append(f"{mp.get('zero_two', 0)} msgs in context\n", style=C_DIM)
    content.append(f"  log {m.get('log_entries', 0)} turns · persists ✓", style=C_DIM)
    return Panel(content, title="[bold]MEMORY[/]", border_style=C_MOONLIGHT, box=box.ROUNDED)
```

**Step 2:** Left column: vram → memory → services. Verify + commit: `git commit -m "ui(v1): MEMORY panel — per-persona context depth"`

### Task 6: V1 UI — TYPE TO TALK chat box

**Objective:** Type-to-talk in v1: input thread → POST :8760/chat, replies shown in LAST TURN.

**Files:**
- Modify: `engines/voice/voice_tui.py` (port `_input_thread` + `make_textbox` from voice_tui_v2.py:1045,106 — adapt: single-line prompt in footer area; replies arrive via /last_result polling)

**Step 1:** Port the raw-mode input thread from v2 (lines ~1045-1105): reads stdin in raw mode, on Enter POSTs:
```python
def post_chat(text):
    req = urllib.request.Request("http://127.0.0.1:8760/chat",
        data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10)
```
**Step 2:** Footer becomes: `[type + Enter send · Tab persona · Ctrl+C exit]` when TTY.
**Step 3:** Verify: `tmux send-keys -t v1 "hello starlight" Enter` → LAST TURN panel updates within ~2s.
**Step 4:** Commit: `git commit -m "ui(v1): type-to-talk chat box → POST /chat"`

### Task 7: V1 UI — LIVE ASR partials strip

**Objective:** Rolling live-transcript line under MIC & WAKE (the streaming feel).

**Files:**
- Modify: `engines/voice/voice_tui.py` (port `make_live_asr` logic from v2:704 — background WS client to :8765 storing last partial; render one cyan line under the wake meters)

**Step 1:** Add a daemon thread WS client (pattern: `engines/voice/live_asr.py` already has `ASR_WS_URL`) storing `{"partial": text}` into a module-level `LIVE_ASR["last"]`.
**Step 2:** In `make_mic_meter()`, append:
```python
if LIVE_ASR.get("last"):
    content.append(f"\n  🎙 {LIVE_ASR['last'][:42]}", style=C_ACCENT)
```
**Step 3:** Verify: speak → capture-pane shows rolling partial; silence → fades.
**Step 4:** Commit: `git commit -m "ui(v1): live ASR partials strip in MIC & WAKE"`

### Task 8: Docs + final regression

**Objective:** Update help text and prove the whole thing.

**Files:**
- Modify: `cli/switchboard.py` usage (voice ui help lines)
- Modify: `docs/TUI_SPEC.md` if it describes ui2 path

**Step 1:** Help: `voice ui — v1 original dashboard (primary)` / `voice ui2 — v2 dashboard`.
**Step 2:** Full regression:
```bash
starlight voice ui      # renders, all panels live, no tracebacks (tmux 20s run)
starlight voice ui2     # still works
starlight voice gpu on/off  # starts/stops parakeet-asr
curl -s localhost:8760/sysmon | grep parakeet    # active
```
**Step 3:** Commit + push: `git push origin master:main`

---

## Risks & tradeoffs

- **300ms refresh + more panels** = more polling; mitigate: fetch /perf /last_result /memory at 2s cache like v2 does (systemctl results already cached 5s).
- **WS partials thread** must die cleanly on Ctrl+C (daemon=True + try/except in main).
- **Layout overflow** on short terminals: v1 Layout auto-shrinks panels; keep panels ≤6 lines each.
- **Do not** delete v2 (`voice_tui_v2.py`) — it's the `ui2` fallback.

## Open questions

- Persona switch via Tab (v2 has it) — include in Task 6 or keep v1 pure? (Default: include, it's cheap.)
- Should LAST TURN also show barge-in interrupted turns? (Default: show as-is.)
