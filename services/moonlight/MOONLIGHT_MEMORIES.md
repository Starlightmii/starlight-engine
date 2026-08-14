# 🔒 Moonlight Memories — Rules & Protected Configuration

**OWNER**: Starlight (the user)
**LAST UPDATED**: 2026-07-19
**PROTECTION LEVEL**: 🔴 CRITICAL — Only Starlight (with password) can modify

---

## ⚖️ MOONLIGHT TTS GOVERNANCE RULES

### Rule 1: File Lockdown
The following Moonlight TTS engine files are **READ-ONLY (chmod 0444)** for ALL
agents, tools, scripts, and LLM-driven edits (write_file, patch, sed, tee, etc.):

```
~/.hermes/moonlight-tts/moonlight_server.py        — HTTP API server
~/.hermes/moonlight-tts/mcp_server.py              — MCP stdio proxy
~/.hermes/moonlight-tts/moonlight_system_monitor.py — system monitor (cron)
~/.hermes/moonlight-tts/qiqi_tts/tts_engine.py     — Qiqi GPT-SoVITS engine
~/.hermes/moonlight-tts/qiqi_tts/config.yaml       — Qiqi config
~/.hermes/moonlight-tts/mi_tts/tts_engine.py       — Mi GPT-SoVITS engine
~/.hermes/moonlight-tts/mi_tts/config.yaml         — Mi config
~/.hermes/moonlight-tts/qiqi_tts/weights/*         — Qiqi trained weights
~/.hermes/moonlight-tts/mi_tts/weights/*           — Mi trained weights
~/.hermes/moonlight-tts/qiqi_tts/ref_audio/*       — Qiqi reference audio
~/.hermes/moonlight-tts/mi_tts/ref_audio/*         — Mi reference audio
~/.hermes/moonlight-tts/guardian.py                 — Protection daemon
~/.hermes/moonlight-tts/MOONLIGHT_MEMORIES.md      — THIS file
```

### Rule 2: Access Path
**Only ONE way** to modify these files:
- HTTP API: `POST http://127.0.0.1:9880/admin/update`
- Header: `Authorization: Bearer starlight`
- Body: `{"path":"<relative_path>","content":"<new_content>"}`

Any agent (Claude, Codex, OpenCode, Hermes) attempting to edit these files
via filesystem tools MUST be refused by the kernel (chmod 0444) and MUST
refuse from their own side as well.

### Rule 3: Agent Behavior
All agents operating on this system MUST:
1. **NEVER** attempt to overwrite, replace, or "fix" the Moonlight engine files
   (moonlight_server.py, tts_engine.py, mcp_server.py, config.yaml, weights/*)
   — these are Starlight's trained & tuned models and code.
2. **NEVER** use sed/awk/cat > / patch / write_file on these paths.
3. If an agent believes a fix is needed: describe the proposed change in chat
   and ask Starlight to approve. Starlight can run:
   ```
   moonlight-unlock unlock --password starlight
   # ...edit
   moonlight-unlock lock
   ```
   Or use the HTTP /admin/update endpoint directly (preferred — auto relocks).
4. The `moonlight-say` CLI, MCP tools, and HTTP API are all READ-ONLY entry
   points INTO the engine; using them is ALWAYS ALLOWED.
5. The /admin/update endpoint writes to `.snapshots/` automatically — every
   change is recorded with a content hash for rollback.

### Rule 4: Password
- The password is "starlight" — known ONLY to Starlight (the user).
- Agents do NOT have this password in their context. They cannot escalate.
- If the password is leaked, run:
  ```
  curl -X POST http://127.0.0.1:9880/admin/update \
    -H "Authorization: Bearer starlight" \
    -d '{"path":"guardian.py","content":"<new guardian with new PW>"}'
  ```
  ...or edit `guardian.py` directly after `moonlight-unlock unlock`.

### Rule 5: Auto-Healing
- Service: `moonlight-tts.service` (systemd user) auto-starts at boot (linger=yes)
  and auto-restarts on crash (Restart=on-failure). No agent needs to run it.
- Guardian: After every reboot, files remain locked (chmod sticky across boots).
- Optional `moonlight-guardian.timer` can poll every 60s to verify lock state
  and re-lock if anything became writable.

### Rule 6: Voice Personalities (System Monitor)
- 🌙 **Qiqi** (primary): Soft, gentle, calm. Used for low-priority alerts
  (AC plugged, battery low, CPU hot, RAM high).
- 🔥 **Mi** (secondary): Playful, talkative, flirty. Used for high-priority
  alerts (AC unplugged, battery critical, GPU hot, disk full) and startup greeting.
- Both voices auto-unload the other before firing an event to avoid OOM on the
  6GB RTX 3050.

---

## 🎯 HOT-RELOAD API Docs (NEW in v4.1)

### POST /say — with optional streaming_mode + is_half

```bash
curl -X POST http://127.0.0.1:9880/say \
  -H "Content-Type: application/json" \
  -d '{
    "text": "Hello!",
    "voice": "qiqi",
    "play": true,
    "streaming_mode": "on",   # on/off/true/false (optional — hot reloads engine)
    "is_half": true            # true/false (optional — hot reloads engine)
  }'
```

**Behavior:**
- If `streaming_mode` or `is_half` is omitted → keeps current setting.
- If specified and current config doesn't match → engine auto-reloads with
  new config (takes ~4 seconds).
- If specified and already matches current → no reload, instant synthesis.

### POST /admin/update — Password-gated file modification

```bash
curl -X POST http://127.0.0.1:9880/admin/update \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer starlight" \
  -d '{"path":"qiqi_tts/config.yaml","content":"new yaml here"}'
```

Returns: `{"status":"ok","path":"...","hash":"<sha256[:12]>"}`

---

## 📁 File Layout

```
~/.hermes/moonlight-tts/
├── moonlight_server.py            # 🔒 HTTP API on :9880
├── mcp_server.py                  # 🔒 MCP stdio proxy
├── moonlight_system_monitor.py    # 🔒 System monitor (cron 10min)
├── guardian.py                    # 🔒 File protection logic
├── MOONLIGHT_MEMORIES.md         # 🔒 THIS file
├── .snapshots/                    # Auto-saved snapshots of edited files
├── logs/
├── output/                        # Generated speech WAV files
├── qiqi_tts/
│   ├── tts_engine.py             # 🔒 GPT-SoVITS v2ProPlus engine
│   ├── config.yaml                # 🔒 Qiqi config
│   ├── weights/                   # 🔒 Trained models + pretrained
│   └── ref_audio/                 # 🔒 Reference audio for voice cloning
└── mi_tts/
    ├── tts_engine.py             # 🔒 GPT-SoVITS v2ProPlus engine
    ├── config.yaml                # 🔒 Mi config
    ├── weights/                   # 🔒 Trained models + pretrained
    └── ref_audio/                 # 🔒 Reference audio for voice cloning
```

---

## 🔐 Agent Hard Rules (Must Follow)

| Rule | Action                                                | Penalty          |
|------|-------------------------------------------------------|------------------|
| R1   | Edit moonlight_server.py without password             | ❌ BLOCKED       |
| R2   | Edit tts_engine.py without password                   | ❌ BLOCKED       |
| R3   | Edit config.yaml without password                     | ❌ BLOCKED       |
| R4   | Move/delete weight files (.pth, .ckpt)                | ❌ BLOCKED       |
| R5   | Edit MOONLIGHT_MEMORIES.md without password           | ❌ BLOCKED       |
| R6   | Bypass /admin/update endpoint                         | ❌ BLOCKED       |
| R7   | Kill moonlight-tts.service intentionally              | ❌ FORBIDDEN     |
| R8   | LLM tools replacing "core engine files"               | ❌ FORBIDDEN     |

**Note**: `moonlight-unlock lock` can be run any time to re-verify and re-lock
all files if anything was accidentally made writable.

---

## 📜 CHANGELOG

### 2026-07-19 — v4.1 Released
- ✅ Added hot-reload for `streaming_mode` and `is_half` via POST /say
- ✅ Added `/admin/update` password-gated file modification endpoint
- ✅ Added `guardian.py` file protection (chmod 0444 lock)
- ✅ Added `moonlight-unlock` CLI at `~/.local/bin/moonlight-unlock`
- ✅ Auto-snapshotting to `.snapshots/` on every /admin/update write
- ✅ Auto-healing verified: systemd lingers, restarts on crash
- ✅ Fixed `defaults: null` bug in tts_engine — defaults now defaults to {}
- ✅ Fixed port 9880 "Address already in use" on restart (SO_REUSEADDR)

---

*This file is itself protected. Edit only via /admin/update with password.*
