#!/usr/bin/env bash
# Step A (2026-10-17): safely sync repo unit files into the systemd user dir.
#
# Why this exists: copying services/*.service over ~/.config/systemd/user/
# by hand already caused one outage. The repo copy of moonlight-tts.service
# pointed ExecStart at engines/tts/lite_server.py, which runs
# lite_server.py under the moonlight-v2 venv - whose transformers
# lacks dtype=, so every voice load died. This script refuses to do that
# again: it diffs, checks the interpreter and every path in ExecStart
# actually exist, runs systemd-analyze verify, and only then copies.
#
# Usage:
#   tools/apply_units.sh            # verify + copy + daemon-reload
#   tools/apply_units.sh --check    # verify only, exit 1 on drift
#   tools/apply_units.sh --no-restart
#
# Never applies Requires= between voice services: Requires propagates
# STOPS, so restarting one service would kill the others. Wants= + After=
# gives ordering without coupling lifetimes.
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNITS=(starlight-asr starlight-llm)
CHECK_ONLY=0
DO_RESTART=1
for a in "$@"; do
  case "$a" in
    --check) CHECK_ONLY=1 ;;
    --no-restart) DO_RESTART=0 ;;
    *) echo "unknown arg: $a" >&2; exit 2 ;;
  esac
done

fail=0
note() { printf '  %-8s %s\n' "$1" "$2"; }

echo "== 1. inter-service coupling =="
for u in "${UNITS[@]}"; do
  live=$(systemctl --user show "$u.service" -p Requires --value 2>/dev/null)
  bad=$(printf '%s\n' "$live" | tr ' ' '\n' | grep -E '^(starlight-asr|starlight-llm)\.service$' || true)
  if [[ -n "$bad" ]]; then
    note "WARN" "$u has Requires= $bad  (propagates stops - use Wants=)"
    [[ $CHECK_ONLY -eq 0 ]] && fail=1
  else
    note "ok" "$u: no Requires= between voice services"
  fi
done

echo "== 2. repo vs live diff =="
for u in "${UNITS[@]}"; do
  src="$REPO/services/$u.service"
  dst="$HOME/.config/systemd/user/$u.service"
  if [[ ! -f "$src" ]]; then note "SKIP" "$u: no repo unit"; continue; fi
  if [[ ! -f "$dst" ]]; then note "NEW" "$u: live unit missing"; continue; fi
  if diff -q "$src" "$dst" >/dev/null; then
    note "same" "$u"
  else
    note "DIFF" "$u"
    diff -u "$dst" "$src" | sed 's/^/        /' | head -20
    [[ $CHECK_ONLY -eq 0 ]] && fail=1
  fi
done

echo "== 3. ExecStart sanity (interpreter + paths must exist) =="
for u in "${UNITS[@]}"; do
  src="$REPO/services/$u.service"
  [[ -f "$src" ]] || continue
  # ExecStart may span lines with trailing backslashes
  exec_line=$(sed -e :a -e '/\\$/N; s/\\\n/ /; ta' "$src" | grep -m1 '^ExecStart=' || true)
  [[ -z "$exec_line" ]] && { note "FAIL" "$u: no ExecStart"; fail=1; continue; }

  # first token = interpreter
  interp=$(sed 's/^ExecStart=//' <<<"$exec_line" | awk '{print $1}')
  if [[ ! -x "$interp" ]]; then
    note "FAIL" "$u: interpreter missing/not executable: $interp"; fail=1; continue
  fi
  note "ok" "$u: interpreter $interp"

  # every absolute path appearing in the command must exist
  badpath=""
  for p in $(grep -oE '(/[A-Za-z0-9._@%+=-]+)+' <<<"$exec_line" | sort -u); do
    [[ "$p" == "-m" || "$p" == "-u" || "$p" == "-p" || "$p" == "-ngl" ]] && continue
    [[ -e "$p" ]] || badpath="$badpath $p"
  done
  if [[ -n "$badpath" ]]; then
    note "FAIL" "$u: ExecStart path(s) do not exist:$badpath"; fail=1
  else
    note "ok" "$u: all ExecStart paths exist"
  fi

  # Guard the trap that broke TTS on 2026-10-17: moonlight-tts once pointed at
  # run_moonlight_tts.sh -> moonlight_server.py under the moonlight-v2 venv,
  # whose transformers rejects dtype=, so every voice load died. That wrapper is
  # now removed; lite_server.py + the dedicated tts-lite-venv is the engine.
  if grep -qE 'run_moonlight_tts|moonlight_server|moonlight-tts/\.venv' "$src"; then
    note "FAIL" "$u points at a retired wrapper/venv (run_moonlight_tts|moonlight_server|moonlight-tts/.venv)"; fail=1
  fi
done

echo "== 4. systemd-analyze verify =="
for u in "${UNITS[@]}"; do
  src="$REPO/services/$u.service"
  [[ -f "$src" ]] || continue
  out=$(systemd-analyze --user verify "$src" 2>&1 | grep -vi "^$" || true)
  if [[ -z "$out" ]]; then note "ok" "$u"; else note "WARN" "$u: $out" | head -5; fi
done

if [[ $fail -ne 0 ]]; then
  echo
  echo "REFUSING to copy: fix the FAIL lines above first."
  exit 1
fi

if [[ $CHECK_ONLY -eq 1 ]]; then
  echo; echo "--check: everything in order (nothing copied)"
  exit 0
fi

echo
echo "== 5. copy + reload =="
for u in "${UNITS[@]}"; do
  src="$REPO/services/$u.service"; dst="$HOME/.config/systemd/user/$u.service"
  [[ -f "$src" ]] || continue
  if diff -q "$src" "$dst" >/dev/null 2>&1; then note "skip" "$u (identical)"; continue; fi
  cp -v "$src" "$dst"
done
systemctl --user daemon-reload
note "ok" "daemon-reload done"

if [[ $DO_RESTART -eq 1 ]]; then
  echo "== 6. restart in order asr -> tts -> llm, health check each =="
  wait_ready() { # unit, url, needle, tries
    for _ in $(seq 1 "$4"); do
      if curl -sf -m 4 "$2" 2>/dev/null | grep -q "$3"; then note "ok" "$1 healthy"; return 0; fi
      sleep 3
    done
    note "FAIL" "$1 not healthy"; return 1
  }
  systemctl --user restart starlight-asr.service
  wait_ready starlight-asr http://127.0.0.1:8780/health/ready '"state": *"ready"' 60 || exit 1
  systemctl --user restart moonlight-tts.service
  wait_ready moonlight-tts http://127.0.0.1:9880/health '"status": *"ok"' 40 || exit 1
  systemctl --user restart starlight-llm.service
  wait_ready starlight-llm http://127.0.0.1:8081/health 'ok' 40 || exit 1
fi
echo; echo "done."