# ASR history timeline (Phase 1) — 2026-09-05

Provenance: git log of `~/Projects/starlight` engines/asr + Hermes session
archaeology (session_search; primary session `20260816_153014_d88028`) +
in-file comment archaeology. Every fix below is real and traced.

## Timeline (commit → what broke → fix)

- `7ec880d` — Parakeet-unified-en-0.6b as drop-in Nemotron replacement.
  Joint offline+streaming model; offline path only was ever wired.
- `d3c147a` — Per-call dataloader churn fix. NeMo's `transcribe()` built a
  fresh Lhotse dataloader per call (num_workers=8 + pin_memory) → forked 8
  workers, pinned ~4–5GB, never fully released → RSS 1GB→5.6GB → health misses
  during churn → watchdog restarted the service every ~8 min (122 restarts
  by 11:15 that day). Fix: batch_size=1, num_workers=0 inline. Also: watchdog
  initial-grace window, GIL-starve audio cap.
- `6c61cc0` — Watchdog probed a phantom `model_loaded` key in /health JSON
  (actual key: `state`) → false misses → the REAL 4-min restart loop found
  later. Fix: probe the real key.
- `096cf1b` — Nemotron ASR removed entirely (rollback = re-add; not kept).
- `f048d4c` — `_LISTEN_FDS` latent NameError (WS socket fds tracked for
  fd-based supervision).
- 2026-09-01 (watchdog busy-tolerance, in asr_watchdog.py docstring): admin
  health probe timing out during a long transcribe is BUSY, not DEAD (a 3-min
  YouTube monologue triggered the 12:23 restart loop). Fix: on timeout, check
  process alive + CPU-consuming → healthy. Health probes MUST hit
  `127.0.0.1:8766/health`, never raw-probe the WS port :8765.

## Live operational notes

- systemd: `parakeet-asr.service` — GPU FP16, admin :8766, WS :8765,
  MemoryHigh=10G, ExecStartPre tts-off drop-in, nightly restart timer.
  **Do not touch the unit or timer.**
- Known log noise: RESOLVED 2026-09-06. Two probers found and fixed:
  `engines/voice/main.py` `_tui4_stats` (raw TCP probe of :8765 every 2s —
  now probes :8766, reports under the "8765" key) and the websockets
  server's own "opening handshake failed" spam (logging.Filter installed;
  raw zero-byte connects no longer trace). tui4 doctor `_c_parakeet` also
  moved to :8766/health. Verified: 0 handshake lines post-restart, ports
  telemetry correct, 21/21 tests green.
- Consumers (all must survive any server change): `engines/voice/voice_loop.py`
  (drains partials; `{"type":"end"}` → waits final), `engines/voice/asr_watchdog.py`
  (:8766 health only), `engines/core/engine.py` (:8766 status), `cli/switchboard.py`,
  `packages/hud/server.mjs` (`/asr` proxy → :8765), `engines/asr/client.py`,
  `engines/asr/parakeet_stt_tui.py`, `engines/asr/live_stt_terminal.py`
  (repo copy of `user_scripts/starlight_stt_terminal.py` — same tool, now
  tracked; captures via the `pipewire` ALSA device so it shares the mic
  with capture_daemon instead of failing busy on `sysdefault:CARD=PCH`).
- Repo conventions: local `master` → `git push origin master:main`; model
  weights gitignored; **scoped `git add` only** (tui4 WIP is untracked — never
  `git add -A`, never stash).
- OmniRouter subagents died 7/7 (503 + ctx overflow) → all research done
  in-session (see RESEARCH_streaming.md).
