#!/usr/bin/env bash
# verify-all.sh — run every UI/UX probe suite in sequence, stop on first fail.
# Usage: bash verify-all.sh   (expects preview server on :4173 for DOM suites)
set -u
cd "$(dirname "$0")"

# 1. static build gate (no server needed)
echo "── build ──"
npm run build >/dev/null 2>&1 || { echo "BUILD FAIL"; exit 1; }
echo "build OK"

# 2. start preview if not already up
if ! curl -s --max-time 2 -o /dev/null http://localhost:4173/; then
  echo "── starting preview ──"
  npm run preview -- --port 4173 --strictPort >/dev/null 2>&1 &
  PREVIEW_PID=$!
  sleep 3
else
  PREVIEW_PID=""
fi
trap '[ -n "$PREVIEW_PID" ] && kill $PREVIEW_PID 2>/dev/null' EXIT

PASS=0; FAIL=0; FAILED=""
for f in verify_boot.cjs verify_modes.cjs verify_p71.cjs verify_p72.cjs \
         verify_p95.cjs verify_p96.cjs verify_p101.cjs verify_p102.cjs \
         verify_p103.cjs; do
  [ -f "$f" ] || continue
  echo "── $f ──"
  if out=$(node "$f" 2>&1); then
    echo "$out" | tail -1
    PASS=$((PASS+1))
  else
    echo "$out" | tail -2
    FAIL=$((FAIL+1)); FAILED="$FAILED $f"
  fi
done

echo ""
echo "════════════════════════════"
echo "verify-all: $PASS passed, $FAIL failed$([ -n "$FAILED" ] && echo " →$FAILED")"
[ "$FAIL" -eq 0 ]
