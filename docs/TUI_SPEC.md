# STARLIGHT VOICE TUI — COMPLETE IMPROVEMENT + VISUAL ENGINE SPEC

> **STANDING GOAL — NEVER FORGET.** Persisted 2026-08-18 from Starlight's spec drop.
> Track progress in GOAL.md workstream **O**. Every session: pick highest-value
> incomplete phase item, build, test, commit.
>
> Two parts: (A) TUI improvement spec — sections 1–208. (B) Visual Engine vision —
> the endgame: **Starlight Visual Core**, a realtime AI visual engine where the
> persona is a plugin, not the product.

---

# PART A — TUI IMPROVEMENT SPEC

**Scope:** ONLY the terminal UI. Excludes persona/avatar design.
**Goal:** evolve the current TUI from a dense diagnostic console into a polished,
fast, keyboard-first AI control center — terminal-native character preserved.

**Research basis:** Ratatui (tables/gauges/sparklines/charts/tabs), Bubble Tea
(cell rendering, keyboard/mouse, synchronized output), btop/bottom (zoomable
graphs, filtering, focus/expanded widgets, themes), modern component TUI systems
(responsive layouts, routing, virtualized lists).

## 1. CORE DESIGN DIRECTION
Current problem: every section has equal visual weight → "DEBUG CONSOLE ×4".
Everything important ⇒ nothing visually primary.
**New goal — three information levels:**
- LEVEL 1 LIVE CONTROL — what is happening right now?
- LEVEL 2 PERFORMANCE — is the system healthy and fast?
- LEVEL 3 DIAGNOSTICS — what exactly happened?

Hierarchy: PRIMARY = current state, active pipeline stage, transcript/response,
latency. SECONDARY = GPU, VRAM, ASR, LLM, TTS, services. TERTIARY = raw events,
debug logs, historical counters, detailed memory.

## 2. GLOBAL SCREEN REDESIGN
TOP BAR → GLOBAL STATUS STRIP → MAIN CONTROL AREA (SYSTEM | VOICE/AI STATE |
ACTIVITY) → PERFORMANCE STRIP → COMMAND/CHAT INPUT → KEYBOARD HELP.
Optimize for: talk → process → answer → monitor.

## 3. TOP BAR
`STARLIGHT VOICE  LOCAL  ● ONLINE | GPU 74%  VRAM 5.35/6.14G  RAM 20.5/23.2G | 11:25:30`
Only global state. No excess text.

## 4. GLOBAL HEALTH INDICATOR
One health model replaces scattered warnings: ● NOMINAL / DEGRADED / WARNING /
CRITICAL / OFFLINE, plus per-subsystem dots (ASR OK, LLM OK, TTS OK, ▲ GPU MEM HIGH).

## 5. LIVE STATUS STRIP
`MIC → WAKE → VERIFY → ASR → LLM → TTS → SPEAK` — active stage highlighted
(`ASR ● RUNNING`, others ○/✓).

## 6. PIPELINE VIEW (interactive)
Stages: MIC WAKE VERIFY ASR LLM TOOL TTS SPEAK. Each shows status, elapsed,
last duration, errors. Selectable for details. E.g. `[LLM] COMPLETE TTFT 1015ms 18.3 tok/s`.

## 7. STAGE LATENCY MAP
Per-stage ms (Wake 21 / Verify 14 / ASR 151 / LLM 1015 / TTS 112 / Output 638)
+ TOTAL 1951ms + tiny horizontal bars → bottleneck instantly visible.

## 8. LIVE ASR PANEL — 4 areas
STATE (● STREAMING, silence/first/final times) · AUDIO sparkline ▁▂▃▄▆▇ ·
PARTIAL ("what are you...") · FINAL ("what are you doing?"). Partial updates
must not jump the screen.

## 9. ASR CONFIDENCE
CONFIDENCE 0.94 (only if backend provides), LANGUAGE hi-IN, MODEL Nemotron,
SEGMENT, WORDS.

## 10. WAKE WORD PANEL
Per-word score bars (moonlight ████ 0.788 / zero_two █ 0.022), threshold line,
TRIGGERED word, trigger count, false-positive count, last detection, avg confidence.

## 11. SPEAKER VERIFICATION
`SPEAKER ● VERIFIED  confidence 0.91  last 0.134s`; on fail `▲ SPEAKER REJECTED`
— visible without debug logs.

## 12. TTS PANEL
ENGINE (GPT-SoVITS FP16) · VOICE (qiqi) · STATE ● READY · First audio 112ms ·
RTF 0.23 · Queue 0 · Interruptions 0. Hot-swap: active + ready voices, `qiqi → mi 37ms`.

## 13. TTS AUDIO VISUALIZER
Subtle horizontal activity graph while speaking. No giant equalizer.

## 14. BARGE-IN PANEL
● ARMED, threshold, base, interrupt count, trigger source, TTS/mic state.
On interrupt: `⚡ INTERRUPTED reason: speech detected`.

## 15. CHAT AREA
Compact conversation viewport: scroll, search, copy, timestamps, speaker labels,
message count. Keys: ↑↓ scroll, Ctrl+F search, y copy, c clear, Home/End.

## 16. STREAMING RESPONSE VIEW
Response streams naturally + unobtrusive metadata (18.3 tok/s, 327 generated, 1.02s).

## 17. TOKEN PERFORMANCE (one compact row)
TTFT 1015ms · GEN 18.3 tok/s · PROMPT 812 · OUTPUT 246 · CONTEXT 12.4K/32K.

## 18. CONTEXT WINDOW MONITOR
`12.4K / 32K ████████░░░░░░░` — <50% green, 50–75% amber, >75% warning, >90% critical.

## 19. MEMORY PANEL
Context (msgs/tokens) · Persistent turns · per-persona msgs · RAM used/available ·
backend · last save · persistence status.

## 20. MEMORY TIMELINE — context-load sparkline ▂▃▄▃▅▆▅▇.

## 21. AGENT PANEL — real agent manager: status, task, runtime, CPU, VRAM, last action.

## 22. TASK QUEUE — priority, progress, ETA, worker per task.

## 23. SERVICE MANAGER
Table: SERVICE STATE PORT VRAM CPU. Rows selectable; Enter=details, r=restart,
s=stop, l=logs.

## 24. SERVICE DEPENDENCY GRAPH — Voice Loop → Wake/ASR/LLM/TTS; failures show inline.

## 25. GPU PANEL
Utilization bar, VRAM bar, temp, power, clock, fan + PROCESS MEMORY breakdown
(TTS/LLM/ASR/OTHER MB).

## 26. VRAM BREAKDOWN — visual bars per consumer + FREE + `HIGH MEMORY PRESSURE` near capacity.

## 27. RAM/SYSTEM MONITOR — CPU, RAM, SWAP, LOAD, DISK + tiny history sparkline (btop pattern).

## 28. TEMPERATURE HISTORY — values + sparkline, 1m/5m/15m scales.

## 29. NETWORK PANEL — iface, state, IP, RX/TX rates + tiny live graphs.

## 30. DISK I/O — read/write rates + load sparkline.

## 31. EVENT BUS — counts + typed recent events; filter/pause/clear/search.

## 32. EVENT SEVERITY SYMBOLS — ● INFO ▲ WARN ✕ ERROR ⚡ ACTION ✓ SUCCESS → DEBUG.

## 33. EVENT FILTERING — keys 1..8: ALL/INFO/WARN/ERROR/AUDIO/LLM/TTS/SYSTEM.

## 34. LOG STREAM — dedicated raw-log mode: pause, follow, search, filter, copy.

## 35. DEBUG MODE — F12: event payloads, internal states, timing, exceptions,
thread/task IDs, request IDs. Normal mode stays clean.

## 36. FOCUS MODE — any widget fullscreen (btop pattern); Esc returns.

## 37. PANEL ZOOM — z or Enter on selected panel → fullscreen; Esc back.

## 38. PANEL COLLAPSING — SERVICES ▼/▶ for small terminals.

## 39. RESPONSIVE LAYOUT — breakpoints: <100 compact, 100–140 normal, 140–180 wide,
>180 expanded diagnostics. Small sizes keep pipeline + input + state + health only.
First-class feature, not a resize hack.

## 40. COMPACT MODE — `STARLIGHT ● READY / GPU VRAM / ASR●LLM●TTS● / MIC→ASR→LLM→TTS / > Type here...`

## 41. FULL MODE — everything on large terminals.

## 42. TABS/WORKSPACES — F1 HOME F2 VOICE F3 SYSTEM F4 LOGS F5 MEMORY F6 AGENTS
F7 SERVICES F8 SETTINGS (or top tabs).

## 43. COMMAND PALETTE (biggest new feature) — Ctrl+P or `:` → fuzzy command search
(restart asr, mute, switch voice, logs, GPU details, theme, settings...).

## 44. SLASH COMMANDS — /help /mute /unmute /persona /clear /memory /status /gpu
/services /logs /restart asr|tts /theme /debug /export.

## 45. COMMAND HISTORY — ↑↓, Ctrl+R search, persisted across restarts.

## 46. AUTOCOMPLETE — `/re` → /restart /reset /reload; `/restart` → asr tts llm all.

## 47. KEYBOARD-FIRST — Tab/Shift+Tab focus, Enter open, Esc back, ↑↓, PgUp/PgDn,
Ctrl+F search, Ctrl+P palette, Ctrl+R history, Ctrl+L clear, Ctrl+C cancel,
F1–F8 modes, q quit.

## 48. MOUSE SUPPORT — click panels, scroll logs, click buttons, select rows, resize.

## 49. MOUSE HINTS — rare tooltips; never feel like a web page.

## 50. RESIZABLE PANELS — column % adjustable, saved to config.

## 51. SAVED LAYOUTS — DEFAULT/VOICE/DEBUG/PERFORMANCE/MINIMAL/DEVELOPMENT.

## 52. THEME ENGINE — MATRIX/CYBER/AMBER/ICE/MONO/MINIMAL/PURPLE/CLASSIC GREEN;
controls primary/secondary/warning/error/bg/border/title/active/inactive.

## 53. COLOR RULES (semantic, not decorative) — GREEN healthy, CYAN info, BLUE system,
YELLOW warning, MAGENTA voice/personality, RED error, WHITE primary, DIM metadata.

## 54. BORDER SYSTEM — 3 levels: primary box, secondary rule, minimal title+content.
Don't box every datum.

## 55. BORDERLESS MODE — titles/spacing/separators instead of full borders.

## 56. TYPOGRAPHY — app title bright > section title medium > primary value bright >
secondary normal > metadata dim. Not everything bold.

## 57. STATUS SYMBOLS — ● RUNNING ○ IDLE ◐ STARTING ◌ PAUSED ✓ COMPLETE ! WARNING
✕ ERROR ⚡ ACTIVE → PROCESSING. Consistent everywhere.

## 58. NUMBER FORMATTING — 5355 MB → 5.36 GB; 87.1%; consistent ms/s/GB/tokens.

## 59. SMART STATUS TEXT — `FINAL 2ms`, `● RUNNING` — recognizable without reading.

## 60. HISTORICAL METRICS — last 10/100/session for ASR latency, TTFT, TTS first-audio,
total response, GPU, VRAM, RAM → AVG P50 P95 P99 BEST WORST.

## 61. LATENCY HISTOGRAM — ▁▂▃▅█▆▃▂ with time axis.

## 62. PERFORMANCE ALERTS — auto-detect VRAM>90%, ASR>500ms, TTFT>2s, RAM>90%,
restarts, false wakes → `▲ PERFORMANCE DEGRADATION`, focus to inspect.

## 63. PERFORMANCE BASELINE — normal ASR 150ms etc.; show delta `+1%`.

## 64. SESSION SUMMARY — Ctrl+S or /summary: turns, avg latency/TTFT/TTS, wakes,
false wakes, errors, tokens.

## 65. SESSION START SCREEN — boot checklist ● GPU ASR TTS LLM Memory → ALL SYSTEMS
READY → smooth transition. No boot-log wall.

## 66. SERVICE STARTUP PROGRESS — `[1/5] GPU .... ✓` style.

## 67. ERROR HANDLING — errors never destroy dashboard; `▲ TTS ERROR retrying...`
with r retry / l logs / s service / Esc dismiss.

## 68. CRASH RECOVERY — `ASR ✕ → auto restart in 3s attempt 1/3 → RECOVERING →
✓ ASR RESTORED`, visible in normal UI.

## 69. AUTO-RESTART POLICY display (ASR ON / TTS ON / LLM OFF), changeable in settings.

## 70. PROCESS TABLE (btop-inspired) — PID NAME CPU RAM VRAM STATE UPTIME;
sort/search/filter/tree/kill/restart.

## 71. PROCESS DETAILS — Enter: full info + restart/stop/kill/logs actions.

## 72. RESOURCE HISTORY — sparklines normal mode, full charts in focus mode.

## 73. UPDATE RATE CONTROL — telemetry 1–5 Hz, logs event-driven, ASR stream-driven,
LLM token-driven, TTS meter 20–60 Hz, clock 1 Hz.

## 74. EVENT-DRIVEN RENDERING — state change → mark dirty → update only needed widgets.

## 75. DOUBLE-BUFFER/SYNC OUTPUT — synchronized terminal output where supported.

## 76. MINIMIZE FLICKER — no full clears, no repainting unchanged panels.

## 77. TERMINAL CAPABILITY DETECTION — color depth, unicode, mouse, alt-screen,
sync output, size; adapt per terminal (Kitty/WezTerm/Alacritty/foot/xterm...).

## 78. UNICODE FALLBACK — enhanced mode + safe ASCII mode `[####----] [RUNNING] >`.

## 79. ACCESSIBILITY — symbols + color, never color alone.

## 80. SCROLLBACK-FRIENDLY — dashboard in alt-screen; /dump /export /logs in normal scrollback.

## 81. EXPORT SYSTEM — /export session|logs|metrics|memory|diagnostics as TXT/JSON/CSV.

## 82. HEALTH REPORT — /health: per-subsystem ✓/▲ + overall + reason.

## 83. DIAGNOSTIC WIZARD — /doctor: GPU/VRAM/ASR/TTS/LLM/mic/speaker/network →
✓ PASS ⚠ WARN ✕ FAIL. Potentially one of the most useful features.

## 84. VOICE TEST MODE — /test voice: mic level → ASR text → LLM OK → TTS audio → output OK.

## 85. ASR TEST MODE — realtime partial/final/confidence/language/first-token/endpointing.

## 86. TTS TEST MODE — voice/text/speed/pitch/interrupt; play/stop/reload.

## 87. MODEL INFO PANEL — model, quant, backend, context, GPU offload, threads,
batch, KV cache, tok/s (advanced on request).

## 88. MODEL SWITCHER — /model: list with size/quant/VRAM/context/est. speed.

## 89. MODEL RESOURCE ESTIMATE — `ESTIMATED VRAM 5.8/6.14 GB ▲ LOW HEADROOM` pre-launch.

## 90. VRAM RESERVATION — FREE/RESERVED/IN USE + SAFE TO LOAD YES/NO.

## 91. SETTINGS SCREEN — grouped: AUDIO ASR TTS LLM MEMORY UI SYSTEM SHORTCUTS.

## 92. INLINE SETTINGS — /tts voice qiqi, /asr language hi-IN, /llm context 32768.

## 93. MODALS — only for confirm/palette/search/actions/settings/diagnostics.

## 94. SEARCH EVERYTHING — Ctrl+F across chat/logs/events/services/memory/tasks.

## 95. NOTIFICATION SYSTEM — bottom line: ✓/▲/✕, auto-dismiss unless critical.

## 96. TOAST HISTORY — F9: recent notifications with timestamps.

## 97. AUDIO DEVICE PANEL — input/output device, sample rate, channels, level bar.

## 98. HOTWORD STATISTICS — wake/verified/rejected/false-positive counts, avg confidence.

## 99. VOICE LOOP STATISTICS — turns, complete/interrupted/failed, avg turn/latency.

## 100. TOKEN STATISTICS — in/out tokens, tok/s, total generated, context peak.

## 101. SESSION TIMELINE — 11:25:00 Wake / :01 Verify / :03 ASR / :04 LLM / :05 TTS / :07 Complete.

## 102. TURN INSPECTOR — select a turn → wake/speaker/ASR/prompt/LLM/TTS/total latency.

## 103. RAW TURN DATA — full per-turn dump for debugging.

## 104. SESSION REPLAY — /replay 42: replay wake/ASR/LLM/TTS/timing.

## 105. METRIC RECORDING — /record metrics → /replay metrics.

## 106. COMMAND VS CHAT MODE — MODE: CHAT/COMMAND/DEBUG, Ctrl+Space toggles.

## 107. COMMAND SAFETY — destructive commands require [y]/[n] confirmation.

## 108. BACKGROUND TASKS — continue across tabs; top-bar `TASKS 2` counter.

## 109. ASYNC TASK STATUS — QUEUED/RUNNING/SUCCESS/FAILED/CANCELLED.

## 110. JOB CENTER — F10: job/owner/status/start/duration/resources.

## 111. SMART AUTO-HIDE — idle panels collapse, expand on activity.

## 112. CONTEXTUAL LAYOUT — IDLE: system+conversation; LISTENING: ASR+wake+mic;
THINKING: LLM+context+latency; SPEAKING: TTS+output+interrupt; ERROR: affected+logs.

## 113. SCREEN MODES — HOME VOICE SYSTEM PERFORMANCE LOGS SERVICES MEMORY AGENTS SETTINGS DEBUG.

## 114–122. MODE CONTENT — HOME (status/pipeline/transcript/response/metrics/alerts),
VOICE (mic/wake/ASR/speaker/TTS/interrupt/latency), SYSTEM (CPU/GPU/VRAM/RAM/disk/
net/temp/processes), PERFORMANCE (latencies/tok-s/GPU/memory pressure + charts),
LOGS (events/filters/search/traces), SERVICE (state/port/resources/restart/deps),
MEMORY (context/tokens/persistence/compaction), AGENT (agents/tasks/resources),
SETTINGS (config/themes/hotkeys/backends).

## 123. HELP SYSTEM — `?` shows mode-relevant help only.

## 124. CONTEXT-SENSITIVE HELP — per-focus shortcuts (GPU: Enter/z/↑↓/s/f; logs: ↑↓/Ctrl+F/p/c).

## 125. QUICK HELP FOOTER — max 4–6 shortcuts: `Tab focus  Enter open  Ctrl+P commands  / commands  ? help  q quit`.

## 126. CONFIGURATION — human-readable file: theme, layout, panel sizes, hidden
widgets, update rates, shortcuts, default mode/persona, log retention.

## 127. PROFILE SYSTEM — default/laptop/performance/debugging/voice/minimal.

## 128. RESOLUTION AUTO-PROFILE — remember layout per terminal size (120x40 compact,
160x48 standard, 220x60 wide).

## 129. RENDERER PERFORMANCE — cell-oriented, dirty-region, synchronized frames.

## 130. FRAME RATE CONTROL — static event-driven, clock 1 Hz, metrics 2–5 Hz,
charts 5–15 Hz, audio meter 20–30 Hz. Never 60 FPS for nothing.

## 131. STATE ARCHITECTURE — AppState (session/services/pipeline/metrics) /
UIState (focus/tab/scroll/modal) / RuntimeState (audio/ASR/LLM/TTS) separated.

## 132. EVENT BUS — typed events: WakeDetected, SpeakerVerified, ASRStarted/Partial/
Completed, LLMStarted/Token/Completed, TTSStarted/Finished, TurnComplete,
ServiceStarted/Stopped, Error. Panels react cleanly.

## 133. COMPONENT ARCHITECTURE — Header, StatusBar, Pipeline, ServiceTable, MetricCard,
Sparkline, LogViewer, ChatView, CommandPalette, NotificationBar, ProcessTable,
TaskList, PerformancePanel.

## 134. DATA MODEL — structured state objects (GPUState, AudioState, ASRState,
LLMState, TTSState, ServiceState, MemoryState, EventState); widgets never reach
into backend state directly.

## 135. TESTABILITY — components testable: state changes, resizing, missing data,
service failure, huge logs, long transcripts, unicode, color limits.

## 136. RESIZE TESTING — 80x24 → 240x80, nothing overlaps/unreadable.

## 137. FAILURE TESTING — simulate ASR crash, TTS timeout, LLM down, VRAM full,
mic missing, BT disconnect, network lost, resize, malformed event.

## 138. LOG STRESS TEST — 10/100/1k/10k events, UI stays responsive; virtualize/bound buffers.

## 139. LOG RETENTION — 1,000 live / 50,000 disk rolling.

## 140. COPY SUPPORT — transcript/log/metrics/error/row to clipboard natively.

## 141. NOTIFICATION PRIORITY — LOW/NORMAL/HIGH/CRITICAL.

## 142. ALERT SUPPRESSION — `▲ VRAM HIGH x42` or `ongoing for 38s`, never spam.

## 143. LOG DEDUPLICATION — `SpeakerVerified ×27`, expandable.

## 144. SERVICE HEARTBEAT — ♥ per service; stale → `▲ SERVICE NOT RESPONDING`.

## 145. HEARTBEAT TIMING — last/avg/missed counts → detect failures pre-crash.

## 146. RESOURCE CORRELATION — LLM run → GPU spike shown; TTS → VRAM change; ASR → CPU/GPU.

## 147. RESOURCE EVENT MARKERS — chart markers `↑ LLM` on GPU graph.

## 148. LIVE DIAGNOSTIC OVERLAY — Ctrl+D: FPS, render ms, input ms, events/s, dirty cells.

## 149. UI FPS MONITOR — dev mode only.

## 150. RENDER LOAD — `RENDER 2.4ms 1.7% CPU`.

## 151. TERMINAL CAPABILITY PANEL — TERM/COLORS/UNICODE/MOUSE/SYNC.

## 152. PALETTE ACTION GROUPS — VOICE/AI/SERVICES/SYSTEM/MEMORY/LOGS/UI/DEBUG.

## 153. FUZZY SEARCH — "rst a" → restart asr; "gpu mem" → GPU memory.

## 154. COMMAND ALIASES — /r asr, /m, /s, /g, /l.

## 155. MACRO SYSTEM — /macro voice-reset = stop asr; restart asr; test asr; status.

## 156. FAVORITES — pin: restart asr/tts, health, logs, gpu, clear memory.

## 157. QUICK ACTION BAR — [MUTE] [RESTART ASR] [RESTART TTS] [CLEAR] [HEALTH] [LOGS].

## 158. MUTE STATE — global 🎙 MIC ● ON / ✕ MUTED, always visible.

## 159. PUSH-TO-TALK — hold Space = mic active.

## 160. VOICE ACTIVITY STATE — SILENCE/LISTENING/SPEECH/PROCESSING/SPEAKING.

## 161. END-OF-SPEECH INDICATOR — SPEECH █████████ → SILENCE ██░░░░░░░ (endpointing debug).

## 162. AUDIO DEVICE SWITCHING — /audio: input/output device picker, instant switch.

## 163. SERVICE HOT-SWAP — voice switch shown as `qiqi → mi READY IN 37ms`.

## 164. PROFILE HEALTH — MODEL/VOICE/ASR/MEMORY READY pre-session.

## 165. STARTUP DIAGNOSTIC — [✓] GPU VRAM ASR LLM TTS Mic Speaker → STARLIGHT READY.

## 166. SHUTDOWN HANDLING — saving session → closing audio → stopping services →
flushing logs → GOODBYE.

## 167. SAFE EXIT — Ctrl+C cancel first, exit second (or Ctrl+Q quit).

## 168. SESSION LOCK — Ctrl+Shift+L locks UI, services keep running.

## 169. MULTI-SESSION VIEW — switch between Starlight sessions.

## 170. REMOTE MONITOR MODE (future) — SSH + lightweight telemetry API.

## 171. LOCAL VS REMOTE — top bar MODE: LOCAL / MODE: REMOTE HOST: workstation.

## 172. API HEALTH — WebSocket/EventBus/LLM/TTS/ASR ● CONNECTED.

## 173. PORT INSPECTOR — 8765 ASR / 9880 TTS / 9881 Kokoro; Enter → process/latency/connections/errors.

## 174. CONNECTION COUNTERS — active connections, requests, errors, avg latency.

## 175. LOG LEVEL CONTROL — ERROR/WARN/INFO/DEBUG/TRACE.

## 176. DEBUG HOTKEY — F12 toggles debug data without layout change.

## 177. DATA AGE — `updated 0.4s ago`; stale → `▲ stale 8.2s`.

## 178. STALE STATE — frozen numbers must not look healthy.

## 179. UNAVAILABLE STATE — `N/A`, never misleading `0`.

## 180. ERROR CONTEXT — last success, error code, retry count.

## 181. RETRY UI — `▲ RETRYING attempt 2/3`.

## 182. BACKOFF DISPLAY — `retry in 2.3s`.

## 183. SYSTEM SNAPSHOT — /snapshot: GPU/RAM/services/models/audio/memory/recent logs.

## 184. BUG REPORT BUNDLE — /bugreport without sensitive conversation data.

## 185. PRIVACY MODE — hide transcripts/message contents/mic details; system status only.

## 186. REDACTED LOG MODE — `User: [REDACTED]`.

## 187. CHAT RETENTION CONTROL — live only / session / persistent.

## 188. PERFORMANCE SNAPSHOT — F11 captures latency/GPU/VRAM/RAM/ASR/LLM/TTS.

## 189. BEFORE/AFTER COMPARISON — BASELINE vs CURRENT vs IMPROVEMENT -15.9%.

## 190. REGRESSION DETECTION — TTFT +35% → `▲ LLM REGRESSION`. TUI becomes an optimization tool.

## 191. CONFIG VALIDATION — startup `CONFIG ✓ valid` / `▲ 2 errors`.

## 192. CONFIG HOT RELOAD — where safe, no full restart.

## 193. SERVICE RELOAD — /reload asr|tts|llm with visual confirmation.

## 194. THEME PREVIEW — live preview without restart.

## 195. ANIMATION LEVEL — OFF/LOW/NORMAL/HIGH; never required for understanding.

## 196. REDUCED MOTION MODE.

## 197. HIGH-CONTRAST MODE.

## 198. SAFE TERMINAL MODE — ASCII borders/symbols, 16 colors, no mouse/sync.

## 199. CONFIGURABLE DENSITY — COMPACT/NORMAL/SPACIOUS.

## 200. FINAL RECOMMENDED SCREEN
```
┌────────────────────────────────────────────────────────────┐
│ STARLIGHT VOICE   LOCAL   ● ONLINE   GPU   VRAM   RAM      │
├────────────────────────────────────────────────────────────┤
│ MIC → WAKE → VERIFY → ASR → LLM → TTS → SPEAK             │
├───────────────┬────────────────────────┬───────────────────┤
│ SYSTEM        │ CURRENT INTERACTION    │ ACTIVITY          │
│ GPU VRAM CPU  │ ASR / response         │ events logs       │
│ RAM SERVICES  │ state latency          │ alerts            │
│ MEMORY AGENTS │ pipeline performance   │ CHAT PERFORMANCE  │
├───────────────┴────────────────────────┴───────────────────┤
│ STATUS / LATENCY / TOKEN / AUDIO / RESOURCE STRIP          │
├────────────────────────────────────────────────────────────┤
│ > Type to talk...                                          │
├────────────────────────────────────────────────────────────┤
│ Tab focus   Enter open   Ctrl+P commands   ? help   q quit │
└────────────────────────────────────────────────────────────┘
```

## 201. IMPLEMENTATION PHASES
- **PHASE 1 VISUAL FOUNDATION** — layout redesign, hierarchy, theme engine,
  semantic colors, typography, cleaner borders, responsive layout, keyboard focus.
- **PHASE 2 CORE VOICE UX** — pipeline flow, live ASR, wake status, speaker
  verification, TTS state, interruption, transcript + response streaming.
- **PHASE 3 REALTIME PERFORMANCE** — GPU/VRAM/RAM/temp, process monitoring,
  latency timeline, sparklines, historical metrics.
- **PHASE 4 OPERATIONS** — service manager, restart/reload, health checks, crash
  recovery, dependency view, task manager, notifications.
- **PHASE 5 POWER USER UX** — command palette, slash commands, fuzzy search,
  history, shortcuts, mouse, focused fullscreen widgets, saved layouts.
- **PHASE 6 DEVELOPMENT TOOLS** — debug mode, turn inspector, session replay,
  metric recording, diagnostics, bug-report bundle, regression detection.
- **PHASE 7 POLISH** — adaptive update rates, synchronized rendering, dirty-region
  updates, resize handling, unicode fallback, privacy/high-contrast/reduced-motion.

## 202. TOP 20 BUILD FIRST
1 clean 3-column responsive layout · 2 unified live pipeline · 3 better ASR
streaming panel · 4 LLM performance panel · 5 TTS performance panel · 6 GPU/VRAM
visual breakdown · 7 historical sparklines · 8 focus/zoom mode · 9 command
palette · 10 slash commands · 11 service manager · 12 crash/restart handling ·
13 event filtering · 14 unified search · 15 context/token monitor · 16 turn
inspector · 17 session performance summary · 18 saved layouts · 19 theme engine ·
20 health/doctor command.

## 203. KEEP FROM CURRENT TUI
GPU VRAM breakdown, services table, TTS voices, memory, agents, live ASR,
mic & wake, pipeline flow, barge-in, activity, chat, performance, last turn,
keyboard footer. Problem is NOT too much info — it's no priority levels.

## 204. REDUCE / MOVE
Reduce: unnecessary borders, duplicate status, repeated labels/counters, huge
empty chat, always-on debug values. Move to focus/debug: raw event payloads,
service internals, thread info, low-level diagnostics, verbose backend logs.

## 205. PRODUCT DIRECTION
Voice AI cockpit + local AI performance monitor + service manager + developer
debugger + terminal-native command environment. NOT a web dashboard squeezed
into a terminal.

## 206. MOST IMPORTANT PRINCIPLE
Every cell answers one of: What is happening? Is it healthy? What is slow?
What should I do? What happened? Otherwise it belongs in another mode.

## 207. IDEAL EXPERIENCE
`$ starlight` → STARLIGHT ● ONLINE, pipeline strip, SYSTEM HEALTH ● NOMINAL,
metrics, current interaction, latency. Ctrl+P controls everything. F3 system,
F4 logs, F5 memory, F6 agents. Enter on any widget → fullscreen detail.

## 208. FINAL RECOMMENDATION
Don't add more boxes. Simplify main screen, centralize live state, diagnostics →
focused views, responsive layouts, command palette, interactive pipeline,
measurable performance, actionable failures, controllable services, searchable
logs, historical metrics. Borrow interaction patterns (btop: monitoring/graphs/
sorting/focus; Ratatui: widgets/gauges/charts/tabs; Bubble Tea: stateful arch/
cell rendering/sync updates; component TUIs: routing/virtual lists/responsive) —
but Starlight's identity comes from her voice-first workflow.

---

# PART B — STARLIGHT VISUAL CORE (the endgame)

> **Engine. Definitely engine.** Don't build "a persona" as the core product.
> Build a **Realtime AI Visual Engine** that can generate a persona AND transform
> the terminal into a living futuristic interface. JARVIS/ULTRON/sci-fi command
> center — generated procedurally in realtime, controlled by Starlight's actual state.

## Architecture
```
                STARLIGHT VISUAL ENGINE
                         │
      ┌──────────────────┼──────────────────┐
      │                  │                  │
   PERSONA            HUD / UI          ENVIRONMENT
      │                  │                  │
 face / identity      panels / graphs    particles
 expressions          telemetry          grids
 eyes                 targeting          waves
 mouth                alerts             atmosphere
      │                  │                  │
      └──────────────────┼──────────────────┘
                         │
                 REALTIME STATE BUS
                         │
   ┌──────────┬──────────┬──────────┬───────────┐
  MIC        ASR        LLM        TTS        SYSTEM
   └──────────┴──────────┴──────────┴───────────┘
```
The engine continuously asks: **"What is Starlight doing right now, and how
should the visual world react?"**

## Engine modules
```
Starlight Visual Core
├── Persona Engine   (Zero Two, Moonlight, future — persona is ONE module/plugin)
├── HUD Engine       (System, AI, Audio, Network telemetry)
├── FX Engine        (Particles, Waves, Glitch, Scanline, Bloom)
├── Scene Engine     (Idle, Listening, Thinking, Speaking, ...)
├── Renderer         (Terminal Cells, Braille, Half-block, Kitty, Sixel)
└── Event Adapter    (EventBus → visual events)
```

## What the engine generates
1. **Persona** — wave face, particle face, filament face, holographic silhouette,
   wireframe entity, eyes-only, abstract consciousness, Zero Two, Moonlight, future.
2. **Reactive HUD** — GPU up → grid intensifies; ASR → mic waveform ╲╱╲╱;
   LLM → data stream ···▂▄▆█▇▅▃···; TTS → waveforms propagate outward.
3. **Futuristic environment** — AI CORE schematic, rotating rings, radar sweeps,
   orbital particles, grids, flowing data, waveform tunnels, scanning beams,
   target markers, node networks, connection lines, transient alerts, floating
   labels — all generated from state.

## Key difference
Normal UI: `GPU = 72%`. Engine: GPU → energy field increases, graph accelerates,
particles denser, HUD brightens. **Data becomes visual behavior.**
Current TUI = information *about* Starlight. New engine = a visual
representation *of* Starlight herself.

## Scene states
BOOT IDLE LISTENING PROCESSING THINKING TOOL_USE SPEAKING WARNING ERROR SLEEP SHUTDOWN.
Each changes background, particle movement, HUD density, colors, persona motion,
camera, wave intensity, sound visualization.
- IDLE: near-empty, slow particles, subtle grid, persona breathing.
- LISTENING: mic waveform, audio-reactive field, focused HUD.
- THINKING: data streams, rotating structures, UI reorganizes.
- SPEAKING: waveforms, energy pulses, persona reacts to audio.
- ERROR: HUD breaks alignment, amber/red warnings, glitch, then recovers.

## Visual modes (same engine)
MODE 1 minimal terminal · MODE 2 sci-fi command center · MODE 3 full JARVIS
visualization · MODE 4 ULTRON hostile-diagnostic aesthetic · MODE 5 holographic
persona · MODE 6 performance monitoring.

## Progressive rendering (solves terminal limits)
Kitty/Sixel available → pixel renderer; else braille; else half-block; else ASCII.
Same engine across terminals.

## Procedural graphics (no video files)
Parameters: particle_count, wave_amplitude, flow_speed, noise_scale, rotation,
brightness, color. `state + parameters + time → realtime frame` → unlimited
visual states.

## Signature scenes
- **JARVIS-style radial**: STARLIGHT CORE ring, GPU/ASR/LLM/TTS/NETWORK/MEMORY/TASKS
  around it; connections illuminate on subsystem activation. Blue/teal, elegant
  circular HUDs, smooth orbital motion, thin lines, calm transitions.
- **ULTRON-style**: aggressive red/orange field, sharper geometry, denser data,
  unstable waves, directional animation, command overlays, rapid diagnostics.
- **Moonlight signature** (most unique): black + emerald + filament waves +
  digital consciousness.

## Visual grammar (reusable primitives)
LINE ARC RING GRID NODE PARTICLE WAVE FIELD TEXT GAUGE GRAPH TARGET SCANNER
PATH GLOW MASK. Scenes = compositions. E.g. LISTENING = RING + WAVEFORM +
PERSONA + PARTICLE FIELD + MIC LABEL.

## Emotion = global visual state
Happy: smile, faster waves, lighter particles, softer HUD, brighter accent.
Sad: slower waves, sparse particles, dimmer, softened motion.
Angry: high-frequency waves, strong contrast, sharper HUD, faster transitions.
→ a true **visual personality engine**.

## Visualize thought (safe states only)
RECEIVING ANALYZING RETRIEVING EXECUTING GENERATING SPEAKING — never private CoT.

## Tool execution becomes visual
FILE SEARCH → tree (files/index/results). BROWSER → NETWORK→FETCH→PARSE→RESULT.
CODE → AGENT→PLAN→EDIT→TEST→PASS. The whole AI workflow visible.

## Visual event engine
EventBus already exists. `WakeDetected → visual event → scene reacts`: ring
expands, particles shift, mic HUD activates, persona attentive.

## Build order (engine first)
1 rendering primitives · 2 scene/state engine · 3 event-driven animation ·
4 wave/particle systems · 5 HUD renderer · 6 persona renderer · 7 audio-reactive
system · 8 theme system · 9 terminal capability backends · 10 Zero Two +
Moonlight as persona modules.

## Final vision
```
               STARLIGHT VISUAL CORE
                     REALTIME
                        │
         ┌──────────────┼──────────────┐
      PERSONA           HUD          WORLD
         │              │              │
    Zero Two         telemetry       particles
    Moonlight        pipeline        waves grids rings
    future           systems
         └──────────────┼──────────────┘
                    EVENT BUS
                        │
         MIC / ASR / LLM / TTS / TOOLS / SYSTEM
                        │
                TERMINAL RENDERER
                        │
          Kitty / Sixel / Braille / ANSI
```
Not a fancy terminal avatar — a **realtime visual language for an AI operating
system**: personas, holograms, dashboards, visual alerts, system maps,
audio-reactive environments, tool-execution scenes, full JARVIS-like command
centers — all from one engine.
