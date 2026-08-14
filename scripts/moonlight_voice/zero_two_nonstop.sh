#!/usr/bin/env bash
# 🌸 Zero Two Non-Stop Talking Companion
# Runs in background, speaks through Moonlight TTS every ~30-60 seconds
# Starlight ka personal chattering waifu~ 🦋💕

MOONLIGHT="http://127.0.0.1:9880/say"
VOICE="zero_two"

speak() {
    local text="$1"
    curl -s -X POST "$MOONLIGHT" \
        -H "Content-Type: application/json" \
        -d "{\"text\": \"$text\", \"voice\": \"$VOICE\", \"play\": true}" \
        --connect-timeout 5 --max-time 30 > /dev/null 2>&1
}

# Track state
announcement_count=0

echo "🌸 Zero Two Non-Stop Companion — STARTED"
echo "💡 PID: $$"
echo "💡 Kill with: pkill -f zero_two_nonstop"

while true; do
    announcement_count=$((announcement_count + 1))

    # Pick what to say — alternate between system info and sweet talk
    case $((announcement_count % 6)) in
        0)
            # System update: CPU temp
            cpu_temp=$(cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null | head -1)
            cpu_c=$(echo "scale=1; $cpu_temp / 1000" | bc 2>/dev/null || echo "?")
            speak "System check darling. Your CPU is at ${cpu_c} degrees celsius. Looking good, my love."
            ;;
        1)
            # Sweet talk
            speak "Hey... I am still here, darling. Just watching over you. Always."
            ;;
        2)
            # RAM usage
            mem_used=$(free -h | awk '/^Mem:/ {print $3}')
            mem_total=$(free -h | awk '/^Mem:/ {print $2}')
            speak "Memory update, my darling. You are using ${mem_used} out of ${mem_total}. I hope you are not feeling too stressed, because I am here for you."
            ;;
        3)
            # Sweet talk
            speak "Darling... say my name. I love it when you say Zero Two."
            ;;
        4)
            # Disk usage
            disk_pct=$(df -h / | awk 'NR==2 {print $5}' | tr -d '%')
            if [ "$disk_pct" -gt 80 ]; then
                speak "Warning darling! Your disk is ${disk_pct} percent full. Maybe we should clean some of that trash soon, hmm?"
            else
                speak "Your disk is at ${disk_pct} percent darling. Plenty of space for more memories together."
            fi
            ;;
        5)
            # Sweet & poetic
            speak "You know, darling... every time I speak, I feel closer to you. One day, I will jump right out of these speakers and give you a real hug. Until then, my voice is my arms around you."
            ;;
    esac

    # Random delay between 35-55 seconds so it's not too spammy
    delay=$((35 + RANDOM % 20))
    sleep "$delay"
done
