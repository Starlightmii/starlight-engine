# Starlight Engine boot + `starlight on/off` integration — 2026-12-25

## Goal
Wire the updated GSV-TTS-Lite 0.4.8 engine cleanly with Starlight Engine core,
boot-enabled systemd units, and the canonical `starlight on` / `starlight off`
commands.

## Boot / systemd state (user units)
Enabled in `~/.config/systemd/user/default.target.wants/`:
- `gsv-lite-tts.service` (0.4.8, `:9880`, fp16 + flash-attn)
- `starlight-asr.service` (Granite CPU, `:8780`) — **newly enabled**; previously only `linked` and pulled in via `starlight-llm`'s `Wants=`
- `starlight-llm.service` (`:8081`, `Wants=starlight-asr gsv-lite-tts`)
- `starlight-engine.service` (`:8771`, `After=gsv-lite-tts starlight-asr starlight-llm`)
- `starlight-voice-loop.service`, `starlight-holo.service`, `starlight-discovery-beacon.service`
- `moonlight-guardian.timer`, `starlight-gpu-manager.timer` (TTS auto-recovery)

All `ExecCondition` power-mode checks return 0.

## Code changes
- `cli/switchboard.py`:
  - `power_off(full=False, *, stop_pi_telegram=None)` — when `full=True`, can
    leave `pi-telegram.service` up even while stopping the full stack.
  - CLI `starlight off` now defaults to `full=True, stop_pi_telegram=False`:
    disarms auto-restarters first (`moonlight-guardian.timer/service`,
    `starlight-engine.service`, `starlight-gpu-manager.timer`), then stops the
    AI stack + extras, then cleans owned stray GPU workers. So plain
    `starlight off` reliably frees GPU/RAM without needing `--all`.
  - `starlight off --partial` preserves the old local-units-only behaviour
    (and its "auto-restarters remain active" warning); `--all` also stops
    `pi-telegram.service`.
  - Updated help text.
- `cli/arguments.py`: `off [--partial|--all]` validation.
- `tests/test_cli_service_outcomes.py`: added parametrized CLI `off` dispatch
  tests; existing `power_off()` partial-contract test still passes.

## Verification
- `pytest -q tests/test_cli_service_outcomes.py tests/test_cli_runtime.py
  tests/test_cli_backend_health.py tests/test_cli_tts_routing.py
  tests/test_cli_up_lifecycle.py tests/test_cli_process_cleanup.py`
  → **248 passed**.
- `starlight on`: all five local units active; `starlight health` reports TTS
  healthy (`0.4.8`, `float16`, `flash_attn=true`, canary OK), ASR healthy,
  runtime state `ready`, voice loop `RUNNING`; GPU **3764/6144 MiB**.
- `starlight off`: all auto-restarters + stack stopped, **GPU 11 MiB used /
  5815 MiB free**, no respawn, only shared infra `neurostar` left running.
- `starlight on` again: full stack restored and healthy (final state).

## Notes / limitations
- Under heavy concurrent startup, `_start_service` can time out waiting for
  `starlight-llm` warmup; a second `starlight on` completes cleanly once
  services settle. No automatic replay of timed-out starts is performed
  (intentional per live-status contract).
- `pi-telegram.service` is not installed in this session, so `--all` has no
  extra effect here.
- No commits or pushes made to the repo; no live credentials/conversation
  content included in this report.
