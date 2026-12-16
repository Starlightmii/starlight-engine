# Starlight Engine contributor guide

This is an existing owner-maintained project. Preserve unrelated working-tree changes and personal runtime data. Do not reset the checkout, remove models, rewrite credentials, or start unrelated services as part of an ordinary fix.

## Entry points and configuration

- `bin/starlight` and repository-root `main.py` are the canonical operator CLI. `engines/voice/main.py` is the running voice service; they are different programs.
- Natural-language CLI requests use the same live chat/provider path as the dashboard. Keep generic host commands, files, processes, terminal and browser tools; do not add prebuilt handlers for individual user tasks.
- The owner's connected Linux machine is the execution target. A separate development workspace is not evidence that a command ran on that machine.
- Query the running `/providers`, `/activity`, `/config` and `/health` APIs for current state. Do not infer the active model from a model filename, environment default, old conversation, or historical task.
- Provider settings are owned by the provider configuration API. Voice settings use the voice `/config` API. The HUD's unrelated engine configuration must not be used as a substitute for live voice settings.
- All settings writes use the local control protocol with a freshly fetched nonce. Reuse `runtime_control` or the existing frontend client. Preserve loopback/Origin protections, the owner's Ask/Full choice, and existing OS privilege guards.

## Truthful live status

- Distinguish the configured next-turn route, the provider frozen for a running task, the last request, and the model reported by the upstream API. A gateway routing-group name does not prove which model answered.
- Telemetry uses a runtime instance ID, generation time and sequence. Handle stale data, disconnection, restart, delayed responses and unsaved editor drafts.
- Keep resource sampling bounded. Report sample age; do not make old values look newly measured or assign previous-turn metrics to a newly selected model.
- A settings save succeeds only after the requested values are acknowledged. Show partial failures and uncertain persistence. An HTTP 200 alone is insufficient.
- Do not automatically replay an action after a lost response. Inspect its outcome first. Read-only status polling is separate from action execution.

## Implementation and verification

- Read applicable instructions and inspect existing callers before changing a shared contract. Coordinate file ownership when working in parallel.
- Preferences use atomic owner-owned storage. Keep transient microphone leases and service operations separate from durable preferences.
- Switching a provider or ASR backend affects the next safe task/stream boundary. Preserve the identity and final result of an already-running operation.
- Use isolated protocol, process and UI fixtures for changes that can affect real tools, credentials, microphones, services or model billing. Hardware-mocked tests must not open the owner's microphone or alter its gain.
- Prefer the configured project interpreter and existing npm scripts. Do not launch the legacy live benchmark merely to perform routine verification.
- Verify actual integration with a small, bounded live check when needed. Preserve its real result, including a timeout or upstream failure; do not convert it into a passing claim.
- Record changed files, meaningful test receipts, deployment state and remaining limitations in a dated report. Keep credentials, prompts and conversation content out of diagnostic reports unless explicitly needed and authorized.

See `docs/SETTINGS_AND_LIVE_STATUS.md` for the configuration flow and `docs/MAINTENANCE.md` for operator checks.
