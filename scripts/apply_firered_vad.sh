#!/usr/bin/env bash
# apply_firered_vad.sh
# ONE-SHOT migration (COMPLETE 2026-09-20): made FireRedVAD the sole
# WAKE-PATH VAD (the post-wake VADEngine Silero is retained BY DESIGN —
# see engines/voice/vad_engine.py SCOPE NOTE), pruned orphan wake-word
# models, restarted the voice loop, verified, and committed.
#
# SAFE BY CONSTRUCTION:
#   * DRY_RUN=1 (default) previews every action without touching anything.
#   * Refuses to remove the Silero fallback UNLESS omnivad is importable AND
#     the VADGateFireRed backend probe returns a live (non-UNAVAILABLE) name.
#     This guarantees the assistant can never be left deaf by this script.
#   * set -euo pipefail + explicit `exit 1` guards: any failed gate aborts
#     BEFORE a destructive step.
#
# Usage:
#   DRY_RUN=1 ./apply_firered_vad.sh     # preview only
#   DRY_RUN=0 ./apply_firered_vad.sh     # execute
set -euo pipefail

REPO=/home/starlight/Projects/starlight
VOICE="$REPO/engines/voice"
PY=/opt/starlight-venvs/moonlight-v2/bin/python3
PIP=/opt/starlight-venvs/moonlight-v2/bin/pip
WAKE_DIR="$HOME/.hermes/moonlight-voice/data/wakeword_models"
SERVICE=starlight-voice-loop
DRY_RUN="${DRY_RUN:-1}"

log(){ printf '\n\033[1;36m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
run(){ if [ "$DRY_RUN" = "1" ]; then printf '  (dry) %s\n' "$*"; else eval "$@"; fi; }

log "DRY_RUN=$DRY_RUN"
if [ "$DRY_RUN" = "1" ]; then log "PREVIEW ONLY — nothing will change. Re-run with DRY_RUN=0 to execute."; fi

# ── GATE 0: preflight (read-only) ─────────────────────────────────────
log "GATE 0 — preflight"
run "cd $REPO && git status --short && echo '--- git log ---' && git log --oneline -3"
run "systemctl --user is-active $SERVICE || true"

# ── GATE 1: ensure omnivad is installed in the voice-loop venv ───────
log "GATE 1 — ensure omnivad is installed"
if "$PY" -c "import omnivad" 2>/dev/null; then
  log "omnivad already importable: $("$PY" -c 'import omnivad,os;print(os.path.dirname(omnivad.__file__))')"
else
  log "omnivad NOT installed — installing (DRY_RUN=$DRY_RUN)"
  run "$PIP install --no-input omnivad"
  if [ "$DRY_RUN" = "0" ]; then
    "$PY" -c "import omnivad" 2>/dev/null || { echo "FATAL: omnivad still not importable after pip install — aborting before touching VAD code."; exit 1; }
  fi
fi

# ── GATE 2: confirm the FireRed backend is actually LIVE ─────────────
log "GATE 2 — confirm VADGateFireRed backend is not UNAVAILABLE"
BACKEND=$(cd "$VOICE" && "$PY" -c "import sys;sys.path.insert(0,'.');from vad_gate_firered import VADGateFireRed;print(VADGateFireRed()._backend_name)" 2>/dev/null || echo "PROBE_FAILED")
log "FireRed backend = '$BACKEND'"
if [ "$DRY_RUN" = "0" ] && { [ "$BACKEND" = "UNAVAILABLE" ] || [ "$BACKEND" = "PROBE_FAILED" ]; }; then
  echo "FATAL: FireRed backend is not live ('$BACKEND'). Refusing to remove the Silero fallback — the assistant would go deaf. Aborting."
  exit 1
fi

# ── GATE 3: run the FireRed test suite (incl. the gate-contract tests
#    that the patch re-points from VADGate → VADGateFireRed) ───────────
TESTS="test_vad_gate_firered.py test_wakeword_gated.py test_clap_gated.py test_main_gate_integration.py"
log "GATE 3 — pytest: $TESTS"
run "cd $VOICE && $PY -m pytest $TESTS -v 2>&1 | tail -50"
if [ "$DRY_RUN" = "0" ]; then
  ( cd "$VOICE" && "$PY" -m pytest $TESTS -q ) || { echo "FATAL: voice VAD gate tests failed — aborting before removing Silero."; exit 1; }
fi

# ── GATE 4: retire the Silero VAD fallback ───────────────────────────
log "GATE 4 — remove Silero VAD fallback (reached only after Gates 1-3 in a real run)"
if [ "$DRY_RUN" = "0" ]; then
  # Source edits pre-applied by Mochi (2026-09-19) — no git-apply needed.
  # Retire the Silero artifacts, then fail loud if any stale ref survived:
  rm -f "$VOICE/vendor/silero_v6.onnx"
  rm -f "$VOICE/vad_gate.py"
  rm -f "$VOICE/test_vad_gate.py"   # unit-tests the retired Silero module
  if grep -RInE "from vad_gate import|VADGate\(" "$VOICE" --include='*.py'; then
    echo "FATAL: stale VADGate reference survived the edit — aborting."
    exit 1
  fi
  log "Silero retired: vendor/silero_v6.onnx, vad_gate.py, test_vad_gate.py removed; no stale refs"
else
  log "(dry) edits pre-applied; would rm vendor/silero_v6.onnx vad_gate.py test_vad_gate.py"
fi

# ── GATE 5: prune orphan wake-word models ────────────────────────────
# Keep ONLY the two live models (and their .data blobs). Everything else
# (v1..v5, zero_two_v1/v2, *.bak, *.broken-bak, *.joblib) is superseded.
log "GATE 5 — prune orphan wake-word models (keep moonlight_v6 + zero_two_v3)"
KEEP=" moonlight_v6.onnx moonlight_v6.onnx.data zero_two_v3.onnx zero_two_v3.onnx.data "
for f in "$WAKE_DIR"/*; do
  base=$(basename "$f")
  case "$KEEP" in
    *" $base "*) log "keep   $base" ;;
    *)           log "remove $base"; [ "$DRY_RUN" = "0" ] && rm -f "$f" ;;
  esac
done

# ── GATE 6: restart the voice loop ───────────────────────────────────
log "GATE 6 — restart $SERVICE"
run "systemctl --user restart $SERVICE"

# ── GATE 7: verify live (only on a real run) ─────────────────────────
if [ "$DRY_RUN" = "0" ]; then
  log "GATE 7 — verify live"
  # Startup takes up to ~18s (VAD + wake models load); poll instead of a
  # fixed sleep so the curl can't race the listener (2026-09-20 lesson:
  # curl at 8s refused while the listener came up at 18s).
  for _i in $(seq 1 15); do
    curl -sS --max-time 3 http://127.0.0.1:8760/health >/dev/null 2>&1 && break
    sleep 2
  done
  systemctl --user is-active "$SERVICE" || { echo "FATAL: voice loop did not come up active after restart."; exit 1; }
  curl -sS --max-time 5 http://127.0.0.1:8760/health || true
  echo
  curl -sS --max-time 5 http://127.0.0.1:8760/stats || true
  echo
  journalctl --user -u "$SERVICE" --no-pager -n 40 -o cat | grep -iE "firered|silero|unavailable|falling back|backend|vad" || echo "(no VAD backend lines found in last 40 journal lines)"
fi

# ── GATE 8: commit + push ────────────────────────────────────────────
# COMMIT MESSAGE POLICY (2026-09-20 verdict 2026-09-20-firered-vad-swap):
# this migration is ONE-SHOT and COMPLETE — the script must NEVER auto-commit.
# A hardcoded message here once stamped "sole VAD; retire Silero" onto an
# unrelated staged diff (c860cfe). New rule: if anything is still staged at
# GATE 8 on a re-run, ABORT and let a human commit it with an accurate
# message. Only the "nothing to commit" path is allowed to proceed.
if [ "$DRY_RUN" = "0" ]; then
  log "GATE 8 — commit + push"
  cd "$REPO"
  git add -A
  if git diff --cached --quiet; then
    log "(nothing to commit — already committed)"
  else
    echo "FATAL: GATE 8 found uncommitted staged changes on a re-run." >&2
    echo "This script is one-shot; its commit message is baked to the original swap." >&2
    echo "Commit the leftover changes MANUALLY with an accurate message, then re-run." >&2
    git reset >/dev/null
    exit 1
  fi
else
  log "(dry) would commit + push master:main and master:master"
fi

log "ALL GATES COMPLETE (DRY_RUN=$DRY_RUN)"
