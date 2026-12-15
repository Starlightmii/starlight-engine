# Starlight Engine maintenance

## Start with the live state

Use `starlight status --json` and `starlight provider status --json`. Check the selected route, the last explicit connection check, active tasks and data freshness. A local model may remain loaded while cloud is selected; GPU residency is not proof that the local model is handling the current request.

The canonical CLI is `bin/starlight` through repository-root `main.py`. The voice service runs `engines/voice/main.py`. The HUD server serves `packages/hud/dist` and proxies the local voice service. Use the installed user service definitions to locate the current runtime; do not infer the live process from a dormant source unit.

## Review a change

1. Record the working-tree state and preserve existing owner edits. Inventory maintained source/configuration separately from generated reports, dependencies, model weights and conversation data.
2. Trace the affected user action through CLI/UI, HTTP contract, persistence, runtime object and returned acknowledgement. A matching label without a runtime effect is a defect.
3. Make a bounded fix. Use existing generic execution facilities and shared clients instead of task-specific canned behavior.
4. Run the smallest meaningful fixture/regression gate for the affected behavior. Broaden testing only for a concrete remaining risk. Syntax checks should not import modules or launch services.
5. Deploy only after the current task state is understood. If an action response is lost, inspect the files, process IDs and API state before another attempt.
6. Record real acceptance results and any outstanding upstream or hardware requirement. A prepared or passing test build is distinct from the production build.

## Useful focused gates

Run the following from `engines/voice` using the project's installed voice interpreter:

```bash
python -m pytest -q tests/test_settings_config_http.py tests/test_runtime_settings.py
python -m pytest -q tests/test_provider_settings.py tests/test_providers_http.py
python -m pytest -q tests/test_live_telemetry.py tests/test_request_observation.py
python -m pytest -q tests/test_llm_store_integrity.py tests/test_provider_stream.py
```

The CLI and HUD also have process/browser fixtures under their own test directories. These fixtures use synthetic endpoints and test-owned browser profiles. They must not issue real provider calls, alter production credentials, or open the owner's microphone.

Live provider checks are explicit operations, not routine status polling. A small read-only host-command acceptance case is sufficient to verify the integrated route when a provider is working; repeated broad model benchmarks are unnecessary for a configuration fix.

## HUD deployment

Save a backup of the currently served build. Copy and verify new hashed assets first, retain old assets for existing tabs, and atomically replace `index.html` last. Verify served bytes against the tested build. The server reads assets per request, so an asset-only deployment does not require a server restart. Restore the saved entry point for rollback while retaining both asset sets.

## Reports and follow-up

Use a dated directory under `reports/` for source inventories, before/after hashes, test logs, service/deployment receipts and live acceptance results. Keep a short index explaining which tests overlap, which results are historical, and which changes are actually loaded. Never include raw API keys, control tokens, prompt bodies or unrelated personal data in a routine maintenance report.

The December 13 settings and live-dashboard work is recorded in `reports/settings-cli-20261213-1305/`. It includes a source inventory and settings ownership inventory. Consult their current files for completion state rather than treating this document as a fixed list of active models or services.
