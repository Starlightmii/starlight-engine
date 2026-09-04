#!/usr/bin/env bash
# P14 regression wall: start a FRESH dev server on 5177, run every verify_p*.mjs
# sequentially against it, kill it on exit. Self-sufficient — no external state.
# Exit 0 = all green. Usage: bash scripts/wall.sh [filter]
set -u
cd "$(dirname "$0")/.."

VITE_PID=""
cleanup() { [ -n "$VITE_PID" ] && kill "$VITE_PID" 2>/dev/null; }
trap cleanup EXIT INT TERM

# fresh server, known-good state (verifiers rely on :5177)
npx vite --port 5177 --strictPort >/tmp/wall_vite.log 2>&1 &
VITE_PID=$!
for i in $(seq 1 30); do
  curl -sf -o /dev/null http://127.0.0.1:5177/ && break
  sleep 1
done
curl -sf -o /dev/null http://127.0.0.1:5177/ || { echo "FAIL: vite never came up"; exit 1; }
echo "vite up (pid $VITE_PID)"

# warm the dev server: first cold load pays vite's on-demand transform, which
# eats most of the fixed-wait verifiers' timing budgets (P14 wall lesson).
node scripts/warmup.mjs || echo "WARN: warmup did not confirm store (continuing)"

pass=0; fail=0; failed=""
for f in scripts/verify_p*.mjs; do
  name=$(basename "$f" .mjs)
  if [ "${1:-}" != "" ] && [[ "$name" != *"$1"* ]]; then continue; fi
  if node "$f" >/tmp/wall_$name.log 2>&1; then
    echo "PASS $name"; pass=$((pass+1))
  else
    echo "FAIL $name"; fail=$((fail+1)); failed="$failed $name"
  fi
done
echo "----"
echo "pass=$pass fail=$fail"
[ $fail -eq 0 ] || { echo "failed:$failed"; exit 1; }
