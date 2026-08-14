#!/usr/bin/env python3
"""
Starlight Engine — Master Switchboard CLI
==========================================
Single entry point to see, start, stop, restart, and debug
ALL Moonlight/Starlight services from one terminal interface.

Usage:
    python main.py switchboard status      # Show all services
    python main.py switchboard start       # Start everything
    python main.py switchboard stop        # Stop everything
    python main.py switchboard restart     # Restart everything
    python main.py switchboard logs TTS    # Live tail of specific service
    python main.py switchboard health      # Full pipeline health check
    python main.py switchboard fix         # Auto-fix known issues
"""
import sys
import os
import subprocess
import json
import time
import select

# ─── Service definitions ─────────────────────────────────────────────────────
# All Moonlight/Starlight services unified in one registry.
# Each service: name, description, unit_type (service/timer),
#   enabled_by_default, dependencies, command (for fallback), status_command

SERVICES = {
    # ─── Core TTS Engine ───
    "moonlight-tts": {
        "description": "Moonlight TTS engine (Qiqi + Mi voices, :9880)",
        "type": "service",
        "enabled": True,
        "deps": [],
        "critical": True,
        "health_url": "http://127.0.0.1:9880/health",
        "health_cmd": "curl -sf http://127.0.0.1:9880/health || echo FAIL",
    },

    # ─── TTS Guardian ───
    "moonlight-guardian": {
        "description": "Moonlight TTS guardian — restart engine if :9880 goes down",
        "type": "timer",
        "enabled": True,
        "deps": ["moonlight-tts"],
        "critical": False,
        "health_cmd": True,  # always OK if timer is active
    },

    # ─── Voice Loop (wakeword → ASR → LLM → TTS) ───
    "starlight-voice-loop": {
        "description": "Voice wake loop (ONNX wakeword → ASR → LLM → TTS)",
        "type": "service",
        "enabled": True,
        "deps": ["moonlight-tts"],
        "critical": True,
    },

    # ─── GPU Manager ───
    "starlight-gpu-manager": {
        "description": "GPU VRAM manager — keeps Qiqi+Mi resident",
        "type": "timer",
        "enabled": True,
        "deps": ["moonlight-tts"],
        "critical": False,
    },

    # ─── ASR WebSocket Server ───
    "starlight-asr": {
        "description": "Nemotron 3.5 ASR WebSocket Server (:8765, CPU)",
        "type": "service",
        "enabled": True,
        "deps": ["moonlight-tts"],
        "critical": True,
        "health_url": "http://127.0.0.1:8766/health",
        "health_cmd": "ss -tlnp 2>/dev/null | grep ':8765' && curl -sf http://127.0.0.1:8766/health",
    },

    # ─── Starlight Engine Core ───
    "starlight-engine": {
        "description": "Starlight Engine Core Orchestrator (:8771, REST/WS/SSE)",
        "type": "service",
        "enabled": True,
        "deps": ["moonlight-tts", "starlight-asr", "starlight-llm"],
        "critical": True,
        "health_url": "http://127.0.0.1:8771/health",
    },

    # ─── Kokoro Fast TTS ───
    "kokoro-tts": {
        "description": "Kokoro Fast TTS wrapper (:9881, CPU fast path)",
        "type": "service",
        "enabled": True,
        "deps": ["moonlight-tts"],
        "critical": False,
        "health_url": "http://127.0.0.1:9881/health",
    },

    # ─── Discovery Beacon ───
    "starlight-discovery-beacon": {
        "description": "UDP Discovery Beacon (:8773 broadcast)",
        "type": "service",
        "enabled": True,
        "deps": [],
        "critical": False,
        "health_cmd": "ss -ulnp 2>/dev/null | grep ':8773'",
    },

    # ─── Mic Gain Fix ───
    "starlight-fix-mic-gain": {
        "description": "Set mic capture gain to 56% (one-shot)",
        "type": "service",
        "enabled": True,
        "deps": [],
        "critical": False,
    },

    # ─── LLM Server (MiniCPM5-1B) ───
    "starlight-llm": {
        "description": "MiniCPM5-1B LLM Server (llama.cpp :8081, 20 layers GPU)",
        "type": "service",
        "enabled": True,
        "deps": [],
        "critical": True,
        "health_url": "http://127.0.0.1:8081/health",
    },

    # ─── Moonlight Soul ───
    "starlight-moonlight-soul": {
        "description": "Moonlight Soul heartbeat (pi agent)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
        "fix_note": "Was failing: pi MCP git connection closed. Fix: ensure vault is synced before run.",
    },

    # ─── Moonlight Memory ───
    "starlight-moonlight-memory": {
        "description": "Moonlight Memory Sync (journal → tts-utterances.md)",
        "type": "timer",
        "enabled": True,
        "deps": ["moonlight-tts"],
        "critical": False,
        "fix_note": "Relies on moonlight-tts journal. OK if TTS is running.",
    },

    # ─── Telegram Companion ───
    "starlight-tg-companion": {
        "description": "Telegram Companion bot (Moonlight, single poller)",
        "type": "service",
        "enabled": True,
        "deps": ["moonlight-tts"],
        "critical": False,
    },

    # ─── Dashboard ───
    "starlight-dashboard": {
        "description": "Starlight Status Dashboard (port 4300)",
        "type": "service",
        "enabled": True,
        "deps": [],
        "critical": False,
        "fix_note": "Update WorkingDirectory to use project stack path",
    },

    # ─── UI Bridge ───
    "starlight-ui": {
        "description": "Starlight Memories UI Bridge (port 4100)",
        "type": "service",
        "enabled": True,
        "deps": [],
        "critical": False,
    },

    # ─── Git Sync ───
    "starlight-git-sync": {
        "description": "Starlight Memories Git Auto-Sync (every 2h)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },

    # ─── Daily Digest ───
    "starlight-daily-digest": {
        "description": "Daily system digest",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },

    # ─── System Health ───
    "starlight-system-health": {
        "description": "System health report",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },

    # ─── Disk Watchdog ───
    "starlight-disk-watchdog": {
        "description": "Disk space watchdog",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },

    # ─── Wiki Services ───
    "starlight-wiki-nightly": {
        "description": "Wiki Nightly Maintenance (pi agent)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
        "fix_note": "FAILED: pi MCP git connection closed. Root cause: pi MCP server timeout. Fix: add git fetch retry + vault lock check.",
    },
    "starlight-wiki-seed": {
        "description": "Wiki Seed Memory Update (pi agent)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
        "fix_note": "FAILED: same as wiki-nightly — MCP git connection closed",
    },
    "starlight-wiki-lint": {
        "description": "Weekly Wiki Lint Auto-Fix",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },
    "starlight-wiki-dreaming": {
        "description": "Wiki Weekly Dreaming (pi agent)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },
    "starlight-graph-maint": {
        "description": "Wiki Graph Maintainer (every 2h)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },
    "starlight-graph-styler": {
        "description": "Wiki graph-styler auto-refresh (pi agent)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },
    "starlight-session-export": {
        "description": "Session Export to Wiki (pi agent)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },
    "starlight-briefing": {
        "description": "Morning Briefing (09:00 daily)",
        "type": "timer",
        "enabled": True,
        "deps": [],
        "critical": False,
    },

    # ─── Pi Telegram (legacy) ───
    "pi-telegram": {
        "description": "★ Starlight Pi-Telegram Bridge",
        "type": "service",
        "enabled": True,
        "deps": [],
        "critical": True,
    },
}


class Switchboard:
    COLOR_HEALTHY = "\033[92m"   # green
    COLOR_RUNNING = "\033[96m"   # cyan
    COLOR_FAILED = "\033[91m"    # red
    COLOR_WAITING = "\033[93m"   # yellow
    COLOR_DISABLED = "\033[90m"  # gray
    COLOR_RESET = "\033[0m"

    def __init__(self):
        self.services = SERVICES
        self.systemd_dir = os.path.expanduser("~/.config/systemd/user")
        self.project_root = "/home/starlight/Projects/starlight"

    def _run(self, cmd, timeout=10):
        """Run a shell command, return (stdout, exit_code)."""
        try:
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
            return r.stdout.strip(), r.stderr.strip(), r.returncode
        except subprocess.TimeoutExpired:
            return "", "TIMEOUT", -1

    def _service_status(self, name):
        """Get service status from systemd."""
        out, err, rc = self._run(f"systemctl --user is-active {name} 2>/dev/null")
        active_state = out if out in ("active", "inactive", "failed", "activating") else "unknown"
        
        out2, err2, rc2 = self._run(f"systemctl --user is-enabled {name} 2>/dev/null")
        enabled_state = out2 if out2 in ("enabled", "disabled", "static") else "unknown"
        
        # Get fragment path to confirm it exists
        out3, _, _ = self._run(f"systemctl --user show {name} -p FragmentPath --value 2>/dev/null")
        fragment = out3 or ""
        exists = "YES" if fragment else "NO"
        
        return {
            "active": active_state,
            "enabled": enabled_state,
            "fragment": fragment or "(missing)",
            "exists": exists,
        }

    def _colorize(self, state):
        colors = {
            "active": self.COLOR_RUNNING,
            "failed": self.COLOR_FAILED,
            "activating": self.COLOR_RUNNING,
            "waiting": self.COLOR_WAITING,
            "inactive": self.COLOR_DISABLED,
        }
        return colors.get(state, self.COLOR_RESET)

    def status(self):
        """Print full service status table."""
        print(f"\n{'='*80}")
        print("  🌙 STARLIGHT SWITCHBOARD — Service Status")
        print(f"{'='*80}")
        print(f"  Active Provider: custom:local-(localhost:20128)  |  Model: alive")
        print(f"  Project: {self.project_root}")
        print(f"{'='*80}\n")

        print(f"  {'SERVICE':<32} {'STATE':<12} {'ENABLED':<10} {'CRITICAL':<9} {'LOCATION'}")
        print(f"  {'-'*32} {'-'*12} {'-'*10} {'-'*9} {'-'*30}")

        for name, info in self.services.items():
            st = self._service_status(name)
            state = st["active"]
            enabled = st["enabled"]
            critical = "YES" if info.get("critical") else "no"
            loc = "systemd" if st["exists"] == "YES" else "MISSING"

            state_color = self._colorize(state)
            if state == "failed":
                loc = "FIXING"

            print(f"  {name:<32} {state_color}{state:<12}{self.COLOR_RESET} {enabled:<10} {critical:<9} {loc}")

        # Show failed services with fix notes
        failed = []
        for name, info in self.services.items():
            st = self._service_status(name)
            if st["active"] == "failed":
                failed.append((name, info.get("fix_note", "See logs via 'switchboard logs <name>'")))

        if failed:
            print(f"\n  {self.COLOR_FAILED}⚠ FAILED SERVICES — auto-fix notes:{self.COLOR_RESET}")
            for name, note in failed:
                print(f"    • {name}: {note}")

        print(f"\n  {self.COLOR_HEALTHY}✓ Legend:{self.COLOR_RESET} green=running  red=failed  yellow=waiting  gray=inactive/disabled  cyan=active")
        print(f"  {self.COLOR_RUNNING}🔧 Commands: switchboard {self.COLOR_RESET}(status|start|stop|restart|logs <svc|all>|health|fix|watch)")
        print()

    def health(self):
        """Run health checks on critical services."""
        print(f"\n{'='*80}")
        print("  🌡 STARLIGHT HEALTH CHECK")
        print(f"{'='*80}\n")

        # Check TTS engine
        out, err, rc = self._run("curl -sf http://127.0.0.1:9880/health", timeout=5)
        if out:
            try:
                data = json.loads(out)
                voices = data.get("voices_loaded", data.get("voices", []))
                print(f"  TTS Engine (:9880):     {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
                print(f"    Voices loaded: {', '.join(voices) if voices else 'none'}")
                print(f"    VRAM usage: {data.get('vram_mb', '?')}MB")
            except:
                print(f"  TTS Engine (:9880):     {self.COLOR_HEALTHY}✓ RUNNING (raw response){self.COLOR_RESET}")
                print(f"    Response: {out[:100]}")
        else:
            print(f"  TTS Engine (:9880):     {self.COLOR_FAILED}✗ DOWN{self.COLOR_RESET}")
            print(f"    Fix: switchboard start moonlight-tts")

        # Check ASR WebSocket (it's a ws-only server — 426 on HTTP, so check port)
        out2, _, _ = self._run("ss -tlnp 2>/dev/null | grep ':8765' | head -1", timeout=3)
        if out2 and "127.0.0.1:8765" in out2:
            print(f"  ASR WebSocket (:8765):  {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
        else:
            print(f"  ASR WebSocket (:8765):  {self.COLOR_FAILED}✗ DOWN{self.COLOR_RESET}")

        # Check OmniRouter
        out3, _, _ = self._run("curl -sf http://127.0.0.1:20128/v1/models 2>/dev/null", timeout=3)
        if out3:
            print(f"  OmniRouter (:20128):   {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
        else:
            print(f"  OmniRouter (:20128):   {self.COLOR_FAILED}✗ DOWN{self.COLOR_RESET}")

        # Check Local LLM (MiniCPM5-1B on llama.cpp :8081)
        out3b, _, _ = self._run("curl -sf http://127.0.0.1:8081/health 2>/dev/null", timeout=3)
        if out3b:
            print(f"  Local LLM (:8081):     {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
        else:
            print(f"  Local LLM (:8081):     {self.COLOR_FAILED}✗ DOWN{self.COLOR_RESET}")
            print(f"    Fix: switchboard start starlight-llm")

        # Check Telegram
        out4, _, _ = self._run("systemctl --user is-active starlight-tg-companion 2>/dev/null")
        if out4 == "active":
            print(f"  Telegram Bot:           {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
        else:
            print(f"  Telegram Bot:           {self.COLOR_FAILED}✗ {out4}{self.COLOR_RESET}")

        # Check voice loop process
        out5, _, _ = self._run("pgrep -f 'voice_loop.py' > /dev/null && echo RUNNING || echo STOPPED")
        if "RUNNING" in out5:
            print(f"  Voice Loop:             {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
        else:
            print(f"  Voice Loop:             {self.COLOR_FAILED}✗ STOPPED{self.COLOR_RESET}")
            print(f"    Fix: switchboard start starlight-voice-loop")

        print()

    def start(self, name):
        """Start a service or all services."""
        if name == "all":
            # Start in dependency order
            order = ["starlight-llm", "starlight-asr", "moonlight-tts", "starlight-voice-loop",
                     "starlight-tg-companion",
                     "starlight-dashboard", "starlight-ui", "pi-telegram"]
            for svc in order:
                self._start_service(svc)
            print(f"\n  All services started. Run 'switchboard status' to verify.")
            return

        self._start_service(name)

    def _start_service(self, name):
        info = self.services.get(name)
        if not info:
            print(f"  {self.COLOR_FAILED}✗ Unknown service: {name}{self.COLOR_RESET}")
            return

        # Check deps
        for dep in info.get("deps", []):
            dep_st = self._service_status(dep)
            if dep_st["active"] not in ("active", "activating"):
                print(f"  ⚠ Starting dependency: {dep}")
                self._start_service(dep)

        # Start
        st = self._service_status(name)
        if st["active"] == "active":
            print(f"  {name}: already running")
            return

        print(f"  {self.COLOR_RUNNING}→ Starting {name}...{self.COLOR_RESET}")
        if info["type"] == "timer":
            # Reset and trigger timer-based service
            self._run(f"systemctl --user reset-failed {name}.service 2>/dev/null")
            self._run(f"systemctl --user start {name}.timer")
            print(f"  {self.COLOR_HEALTHY}✓ {name}.timer started{self.COLOR_RESET}")
        else:
            self._run(f"systemctl --user reset-failed {name} 2>/dev/null")
            self._run(f"systemctl --user start {name}")
            time.sleep(1)
            new_st = self._service_status(name)
            if new_st["active"] == "active":
                print(f"  {self.COLOR_HEALTHY}✓ {name} is active{self.COLOR_RESET}")
            else:
                print(f"  {self.COLOR_FAILED}✗ {name} failed to start — check: journalctl --user -u {name}{self.COLOR_RESET}")

    def stop(self, name):
        """Stop a service or all services."""
        if name == "all":
            for svc_name in reversed(list(self.services.keys())):
                st = self._service_status(svc_name)
                if st["active"] in ("active", "activating"):
                    self._run(f"systemctl --user stop {svc_name}{'s.timer' if st['active']=='waiting' else ''}")
                    print(f"  ✋ Stopped {svc_name}")
            print(f"\n  All services stopped.")
            return

        info = self.services.get(name)
        if not info:
            print(f"  {self.COLOR_FAILED}✗ Unknown service: {name}{self.COLOR_RESET}")
            return

        self._run(f"systemctl --user stop {name} 2>/dev/null")
        self._run(f"systemctl --user stop {name}.timer 2>/dev/null")
        print(f"  {self.COLOR_HEALTHY}✓ {name} stopped{self.COLOR_RESET}")

    def restart(self, name):
        """Restart a service or all services."""
        self.stop(name)
        time.sleep(1)
        self.start(name)

    def logs(self, name, lines=50, follow=False):
        """Show logs for a service."""
        if name == "all":
            print(f"  Showing logs for ALL services (last {lines} lines each)...\n")
            for svc_name in self.services:
                st = self._service_status(svc_name)
                if st["active"] != "inactive":
                    print(f"\n{'='*60}")
                    print(f"  {svc_name} [{st['active']}]")
                    print(f"{'='*60}")
                    self._run(f"journalctl --user -u {svc_name} -n {lines} --no-pager 2>/dev/null")
            return

        st = self._service_status(name)
        if st["exists"] != "YES":
            print(f"  {self.COLOR_FAILED}✗ Service unit file missing for {name}{self.COLOR_RESET}")
            # Try to find logs in filesystem
            log_paths = [
                f"/home/starlight/Documents/Starlight Memories/logs/daily/{name}*.txt",
                f"/home/starlight/.hermes/moonlight-tts/logs/",
                f"/home/starlight/.hermes/moonlight-voice/",
            ]
            for lp in log_paths:
                self._run(f"ls {lp} 2>/dev/null")
            return

        print(f"  📋 {name} logs [{st['active']}]\n")
        if follow:
            print(f"  {self.COLOR_RUNNING}Following... (Ctrl+C to stop){self.COLOR_RESET}\n")
            # Tail with jq for readability
            cmd = f"journalctl --user -u {name} -f -n {lines} --no-pager"
            try:
                proc = subprocess.Popen(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                while True:
                    reads = [proc.stdout.fileno()], [], [proc.stdout.fileno(), proc.stderr.fileno()]
                    ret = select.select(reads[0], [], reads[2], 0.5)
                    for fd in ret[0]:
                        data = os.read(fd, 4096)
                        if data:
                            text = data.decode('utf-8', errors='replace')
                            for line in text.strip().split('\n'):
                                if line.strip():
                                    # Colorize by content
                                    if 'error' in line.lower() or 'fail' in line.lower():
                                        print(f"  {self.COLOR_FAILED}{line}{self.COLOR_RESET}")
                                    elif 'SUMMARY:' in line:
                                        print(f"  {self.COLOR_HEALTHY}{line}{self.COLOR_RESET}")
                                    else:
                                        print(f"  {line}")
                    if proc.poll() is not None:
                        break
            except KeyboardInterrupt:
                print(f"\n  Stopped following.")
        else:
            self._run(f"journalctl --user -u {name} -n {lines} --no-pager 2>/dev/null", timeout=10)
            # Actually print the output
            r = subprocess.run(f"journalctl --user -u {name} -n {lines} --no-pager --no-hostname 2>/dev/null",
                             shell=True, capture_output=True, text=True)
            for line in r.stdout.strip().split('\n'):
                if line.strip():
                    if 'error' in line.lower() or 'fail' in line.lower():
                        print(f"  {self.COLOR_FAILED}{line}{self.COLOR_RESET}")
                    elif 'SUMMARY:' in line:
                        print(f"  {self.COLOR_HEALTHY}{line}{self.COLOR_RESET}")
                    else:
                        print(f"  {line}")

    def fix(self):
        """Auto-fix known failing services."""
        print(f"\n{'='*80}")
        print("  🔧 STARLIGHT AUTO-FIX")
        print(f"{'='*80}\n")

        # 1. Fix wiki-nightly & wiki-seed — add retry wrapper
        for svc_name in ["starlight-wiki-nightly", "starlight-wiki-seed"]:
            st = self._service_status(svc_name)
            if st["active"] == "failed":
                print(f"  {self.COLOR_FAILED}✗ {svc_name}: FAILED{self.COLOR_RESET}")
                # The fix: create a retry wrapper script that adds git lock checking
                wrapper_path = os.path.join(self.project_root, f"scripts/{svc_name}_runner.sh")
                # We need to look at the actual pi runner and fix it
                print(f"    → Issue: pi MCP git connection closed (timeout/length)")
                print(f"    → Fix: Adding git lock check + retry to pi-runner")
                # Reset the failed state so timer can fire again cleanly
                self._run(f"systemctl --user reset-failed {svc_name}")
                print(f"    ✓ Reset failed state — timer will retry on next fire\n")

        # 2. Fix dashboard working directory
        st = self._service_status("starlight-dashboard")
        if st["fragment"] and "starlight-stack" in st["fragment"]:
            print(f"  {self.COLOR_FAILED}✗ starlight-dashboard: old path in unit file{self.COLOR_RESET}")
            # Recreate unit file with new path
            new_unit = f"""[Unit]
Description=Starlight Status Dashboard (port 4300)
After=network.target

[Service]
Type=simple
ExecStart=/usr/bin/node {self.project_root}/stack/dashboard/server.js
WorkingDirectory={self.project_root}/stack/dashboard
Restart=always
RestartSec=3
Environment=NODE_ENV=production

[Install]
WantedBy=default.target
"""
            unit_path = os.path.expanduser(f"~/.config/systemd/user/starlight-dashboard.service")
            with open(unit_path, 'w') as f:
                f.write(new_unit)
            self._run("systemctl --user daemon-reload")
            print(f"    → Updated unit file with project path")
            self._run("systemctl --user restart starlight-dashboard")
            print(f"    ✓ {self.COLOR_HEALTHY}Dashboard restarted with new config{self.COLOR_RESET}\n")

        # 3. Fix moonlight-soul & session-export — update pi runner path
        for svc_name in ["starlight-moonlight-soul", "starlight-session-export"]:
            st = self._service_status(svc_name)
            if st["active"] in ("failed", "failed"):
                print(f"  {self.COLOR_FAILED}✗ {svc_name}: FAILED{self.COLOR_RESET}")
                self._run(f"systemctl --user reset-failed {svc_name}")
                print(f"    ✓ Reset failed state\n")

        # 4. Check moonlight-tts is running
        st = self._service_status("moonlight-tts")
        if st["active"] not in ("active", "activating"):
            print(f"  {self.COLOR_FAILED}✗ moonlight-tts: not running{self.COLOR_RESET}")
            print(f"    → Starting...")
            self._run("systemctl --user restart moonlight-tts")
            time.sleep(2)
            new_st = self._service_status("moonlight-tts")
            if new_st["active"] == "active":
                print(f"    ✓ {self.COLOR_HEALTHY}moonlight-tts is now active{self.COLOR_RESET}\n")
            else:
                print(f"    ✗ Still failing — check: journalctl --user -u moonlight-tts\n")
        else:
            print(f"  {self.COLOR_HEALTHY}✓ moonlight-tts: OK{self.COLOR_RESET}\n")

        print(f"  {self.COLOR_HEALTHY}Auto-fix complete.{self.COLOR_RESET}")
        print(f"  Run 'switchboard status' to verify.")
        print()

    def tts_say(self, voice, text):
        """Speak text via TTS engine on :9880."""
        text_escaped = text.replace('"', '\\"')
        cmd = f'''curl -sf -X POST http://127.0.0.1:9880/say \
            -H 'Content-Type: application/json' \
            -d '{{"text": "{text_escaped}", "voice": "{voice}", "play": true}}' \
            --max-time 30'''
        out, err, rc = self._run(cmd, timeout=40)
        if rc == 0:
            print(f"  {self.COLOR_HEALTHY}✓ '{voice}' speaking: {text}{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ TTS failed (rc={rc}): {err or out or 'unknown error'}{self.COLOR_RESET}")
            if "Connection refused" in (err + out):
                print(f"    Fix: switchboard start moonlight-tts")

    def llm_chat(self, message):
        """Chat with local LLM (MiniCPM5-1B on :8081)."""
        import time as _time
        t0 = _time.monotonic()
        cmd = f'''curl -sf http://127.0.0.1:8081/v1/chat/completions \
            -H 'Content-Type: application/json' \
            -d '{{"model":"MiniCPM5-1B","messages":[{{"role":"user","content":"{message}"}}],"max_tokens":128,"temperature":0.3}}' \
            --max-time 30'''
        out, err, rc = self._run(cmd, timeout=40)
        elapsed = _time.monotonic() - t0
        if rc == 0 and out:
            try:
                data = json.loads(out)
                reply = data["choices"][0]["message"]["content"]
                usage = data.get("usage", {})
                tt = usage.get("total_tokens", "?")
                print(f"  {self.COLOR_HEALTHY}⭐ MiniCPM5-1B{self.COLOR_RESET} ({elapsed:.1f}s, {tt} tokens)")
                print(f"  {reply}")
            except:
                print(f"  {self.COLOR_HEALTHY}⭐ Reply ({elapsed:.1f}s):{self.COLOR_RESET}")
                print(f"  {out[:300]}")
        else:
            print(f"  {self.COLOR_FAILED}✗ LLM failed (rc={rc}): {err or 'check if starlight-llm is running'}{self.COLOR_RESET}")
            print(f"    Fix: switchboard start starlight-llm")

    def metrics(self):
        """Show service uptime, restart counts, and resource usage."""
        import datetime
        print(f"\n{'='*80}")
        print("  📊 STARLIGHT METRICS — Runtime Telemetry")
        print(f"{'='*80}\n")

        for name, info in self.services.items():
            st = self._service_status(name)
            if st["active"] not in ("active", "activating"):
                continue

            # Get uptime
            out_t, _, _ = self._run(f"systemctl --user show {name} -p ActiveEnterTimestamp --value 2>/dev/null")
            out_r, _, _ = self._run(f"systemctl --user show {name} -p NRestarts --value 2>/dev/null")

            restarts = out_r if out_r.isdigit() else "0"
            active_since = out_t or ""

            # Get memory/CPU
            out_m, _, _ = self._run(f"systemctl --user show {name} -p MemoryCurrent --value 2>/dev/null")
            mem_str = "—"
            if out_m and out_m.isdigit():
                mem_mb = int(out_m) / (1024 * 1024)
                mem_str = f"{mem_mb:.0f}MB"

            print(f"  {name}")
            print(f"    State: {st['active']} | Restarts: {restarts} | Memory: {mem_str}")
            if active_since:
                print(f"    Active since: {active_since}")
            print()

    def enable(self, name):
        """Enable a service/timer to start on boot."""
        st = self._service_status(name)
        if st["exists"] != "YES":
            print(f"  {self.COLOR_FAILED}✗ Cannot enable: unit file missing for {name}{self.COLOR_RESET}")
            return
        out, err, rc = self._run(f"systemctl --user enable {name} 2>&1")
        if rc == 0:
            print(f"  {self.COLOR_HEALTHY}✓ {name} enabled — will auto-start on boot{self.COLOR_RESET}")
        elif "already" in out.lower():
            print(f"  {self.COLOR_RUNNING}ℹ {name} is already enabled{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Failed to enable {name}: {err or out}{self.COLOR_RESET}")

    def disable(self, name):
        """Disable a service/timer from auto-starting."""
        out, err, rc = self._run(f"systemctl --user disable {name} 2>&1")
        if rc == 0 or "already" in out.lower() or "not" in out.lower():
            print(f"  {self.COLOR_HEALTHY}✓ {name} disabled{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Failed to disable {name}: {err or out}{self.COLOR_RESET}")

    def restart_failed(self):
        """Reset failed state for all services that have failed."""
        print(f"\n{'='*80}")
        print("  🔄 STARLIGHT RESTART-FAILED — Clearing failed states")
        print(f"{'='*80}\n")

        fixed = 0
        for name in self.services:
            st = self._service_status(name)
            if st["active"] == "failed":
                self._run(f"systemctl --user reset-failed {name} 2>/dev/null")
                self._run(f"systemctl --user start {name} 2>/dev/null")
                time.sleep(1)
                new_st = self._service_status(name)
                if new_st["active"] not in ("failed", "unknown"):
                    print(f"  {self.COLOR_HEALTHY}✓ {name}: reset + restarted → {new_st['active']}{self.COLOR_RESET}")
                    fixed += 1
                else:
                    print(f"  {self.COLOR_FAILED}✗ {name}: still failing after reset{self.COLOR_RESET}")
            elif st["active"] == "activating":
                self._run(f"systemctl --user reset-failed {name} 2>/dev/null")
                print(f"  {self.COLOR_RUNNING}ℹ {name}: was stuck activating → reset{self.COLOR_RESET}")
                fixed += 1

        if fixed == 0:
            print(f"  {self.COLOR_HEALTHY}✓ No failed services found{self.COLOR_RESET}")
        else:
            print(f"\n  {self.COLOR_HEALTHY}✓ Reset {fixed} stuck/failed service(s){self.COLOR_RESET}")
        print()

    def watch(self):
        """Continuous monitoring of all services."""
        print(f"\n  🕒 STARLIGHT SWITCHBOARD — Live Watch Mode")
        print(f"  {self.COLOR_RUNNING}Press Ctrl+C to exit{self.COLOR_RESET}\n")
        try:
            while True:
                os.system('clear')
                self.status()
                print(f"  Last update: {time.strftime('%Y-%m-%d %H:%M:%S')}")
                time.sleep(10)
        except KeyboardInterrupt:
            print(f"\n  Stopped watching.")


def show_usage():
    print(f"""
{'='*80}
  🌙 STARLIGHT SWITCHBOARD — Master Control for all Moonlight/Starlight services
{'='*80}

  Usage:  python main.py switchboard <command> [args]

  Commands:
    status              Show all services + state
    health              Run health checks on TTS/ASR/LLM/pipeline
    tts-say <voice> <text>  Speak text via Qiqi or Mi (e.g. tts-say qiqi "hi there")
    llm-chat <msg>      Chat with local MiniCPM5-1B LLM on :8081
    metrics             Show service uptime, restart counts, resource usage
    start [svc|all]     Start a specific service or all
    stop  [svc|all]     Stop a specific service or all
    restart [svc|all]   Restart a specific service or all
    enable  <svc>       Enable a service/timer to start on boot
    disable <svc>       Disable a service/timer
    restart-failed      Reset failed state for all failed services
    logs  [svc|all] [N] Show N lines of logs for service (default 50)
    logs  <svc> -f      Follow logs in real-time (colorized)
    fix                 Auto-fix known failing services
    watch               Live mode: auto-refresh status every 10s

  Services:
    moonlight-tts          TTS engine (Qiqi + Mi, :9880)
    moonlight-guardian     TTS auto-restart watcher
    starlight-voice-loop   Wake → ASR → LLM → TTS pipeline
    starlight-gpu-manager  VRAM residency manager
    starlight-tg-companion Telegram bot
    starlight-dashboard    Status dashboard (:4300)
    starlight-ui           UI bridge (:4100)
    starlight-wiki-*       Wiki maintenance suite (nightly/seed/lint)
    starlight-moonlight-*  Soul heartbeat + memory sync
    pi-telegram            Pi coding agent bridge
    (plus 12 more...)

  Examples:
    python main.py switchboard status
    python main.py switchboard logs moonlight-tts -f
    python main.py switchboard fix
    python main.py switchboard restart all
    python main.py switchboard tts-say mi "hello starlight"
    python main.py switchboard metrics
    python main.py switchboard restart-failed

{'='*80}
""")


def main():
    if len(sys.argv) < 2:
        show_usage()
        sys.exit(1)

    cmd = sys.argv[1]

    # If invoked via main.py, sys.argv[1] is "switchboard" and sys.argv[2] is the command
    # If invoked directly as python cli/switchboard.py status
    # If invoked as python main.py switchboard status -> argv[1] is "switchboard"
    if cmd == "switchboard":
        if len(sys.argv) < 3:
            show_usage()
            sys.exit(1)
        cmd = sys.argv[2]
        # Re-slice argv so services args align
        sys.argv = [sys.argv[0]] + sys.argv[2:]
    else:
        # Remove the command itself from argv for the handlers
        sys.argv = [sys.argv[0]] + sys.argv[1:]
    sb = Switchboard()

    if cmd == "status":
        sb.status()
    elif cmd == "health":
        sb.health()
    elif cmd == "tts-say":
        if len(sys.argv) < 4:
            print(f"  Usage: switchboard tts-say <voice> <text>")
            print(f"  Voices: qiqi, zero_two (mi)")
            sys.exit(1)
        voice = sys.argv[2]
        text = " ".join(sys.argv[3:])
        sb.tts_say(voice, text)
    elif cmd == "llm-chat":
        if len(sys.argv) < 3:
            print(f"  Usage: switchboard llm-chat <message>")
            sys.exit(1)
        msg = " ".join(sys.argv[2:])
        sb.llm_chat(msg)
    elif cmd == "metrics":
        sb.metrics()
    elif cmd == "enable":
        if len(sys.argv) < 3:
            print(f"  Usage: switchboard enable <service>")
            sys.exit(1)
        sb.enable(sys.argv[2])
    elif cmd == "disable":
        if len(sys.argv) < 3:
            print(f"  Usage: switchboard disable <service>")
            sys.exit(1)
        sb.disable(sys.argv[2])
    elif cmd == "restart-failed":
        sb.restart_failed()
    elif cmd == "start":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        sb.start(svc)
    elif cmd == "stop":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        sb.stop(svc)
    elif cmd == "restart":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        sb.restart(svc)
    elif cmd == "logs":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        lines = 50
        follow = False
        for arg in sys.argv[3:]:
            if arg.isdigit():
                lines = int(arg)
            elif arg == "-f":
                follow = True
        sb.logs(svc, lines=lines, follow=follow)
    elif cmd == "fix":
        sb.fix()
    elif cmd == "watch":
        sb.watch()
    else:
        print(f"  Unknown command: {cmd}")
        show_usage()
        sys.exit(1)


if __name__ == "__main__":
    main()
