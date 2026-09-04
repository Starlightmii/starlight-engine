#!/usr/bin/env bash
# P14 regression wall: run every verify_p*.mjs sequentially, report a table.
set -u
cd "$(dirname "$0")/.."
pass=0; fail=0; failed=""
for f in scripts/verify_p*.mjs; do
  name=$(basename "$f" .mjs)
  if node "$f" >/tmp/wall_$name.log 2>&1; then
    echo "PASS $name"; pass=$((pass+1))
  else
    echo "FAIL $name"; fail=$((fail+1)); failed="$failed $name"
  fi
done
echo "----"
echo "pass=$pass fail=$fail"
[ $fail -eq 0 ] || { echo "failed:$failed"; exit 1; }
