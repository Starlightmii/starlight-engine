#!/usr/bin/env bash
# moonlight-memory-sync.sh — append today's Moonlight TTS utterances to the vault log.
# Independent of Hermes: reads the engine's own journal, not the Hermes session DB.
set -uo pipefail

VAULT="$HOME/Documents/Starlight Memories"
LOG="$VAULT/Wiki/Logs/tts-utterances.md"

# Pull today's spoken-text lines from the Moonlight engine journal:
#   > Frontend processed text: ['...']
journalctl --user -u moonlight-tts --since "today" --no-pager 2>/dev/null \
  | grep -a "Frontend processed text:" \
  | sed -E "s/.*text: \['(.*)'\]/\1/" \
  > /tmp/moonlight-sync-utterances.txt

# Nothing spoken today -> done.
if [ ! -s /tmp/moonlight-sync-utterances.txt ]; then
  echo "moonlight-memory-sync: no utterances today"; exit 0
fi

mkdir -p "$(dirname "$LOG")"; [ -f "$LOG" ] || touch "$LOG"

# Only the newest distinct snippet; dedupe against the last 20 lines (fixed-string).
newest=$(tail -1 /tmp/moonlight-sync-utterances.txt)
snippet="${newest:0:80}"
if grep -qF "$snippet" <(tail -20 "$LOG") 2>/dev/null; then
  echo "moonlight-memory-sync: already logged (no new)"; rm -f /tmp/moonlight-sync-utterances.txt; exit 0
fi

ts=$(date '+%Y-%m-%d %H:%M IST')
# Voice attribution: the /say request echo isn't in the journal, so note the platform.
printf '\n- **%s** — moonlight: "%s"\n' "$ts" "$snippet" >> "$LOG"
echo "moonlight-memory-sync: appended 1 utterance"
rm -f /tmp/moonlight-sync-utterances.txt
exit 0