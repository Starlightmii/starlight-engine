# ⚡ @starlight/cli

> 🌍 **One command for the whole Moonlight OS** — install globally like `codex` or `claude-code`.

```bash
npm i -g ./packages/cli     # from the repo root
starlight up                # 🌙 everything
```

## 🎮 Commands

| Command | What it does |
|---|---|
| `starlight up` 🌙 | engine core (:8771) + HUD (:5174) as one process group — probes ports first, reuses running services, SIGINT cleans up |
| `starlight hud` 🎨 | HUD only — vite dev server on :5199 |
| `starlight cockpit` 🖥️ | terminal cockpit `[moonlight\|zero_two]` |
| `starlight status` 📊 | 22-service status table |
| `starlight health` 🩺 | TTS/ASR/LLM/voice-loop telemetry |
| `starlight <anything>` 🔀 | passes through to the Python switchboard (`start/stop/restart/logs/fix/watch/tts-say/mic/…`) |

## 🧬 Design

- 🪶 **Zero npm dependencies** — Node stdlib only
- 🔍 **Port-probe reuse** — never double-spawns a running service
- 🧹 **Clean shutdown** — one SIGINT tears down the whole group
- 🔧 `STARLIGHT_PYTHON` env overrides the interpreter (default `python3`)

## 📋 Requirements

- 🟢 Node 18+
- 🐍 Python 3.10+ for the engine core (checked at install)
