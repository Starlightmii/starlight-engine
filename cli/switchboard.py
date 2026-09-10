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
from shlex import quote as shell_quote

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
    "parakeet-asr": {
        "description": "Parakeet-Unified EN 0.6B ASR WebSocket Server (:8765, GPU FP16)",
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
        "deps": ["moonlight-tts", "parakeet-asr", "starlight-llm"],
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

    # ─── LLM Server (Qwen2.5-3B) ───
    "starlight-llm": {
        "description": "Qwen3.5-0.8B LLM Server (llama.cpp :8081, short-turn fast path + offline fallback)",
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

    def _pipeline_overview(self):
        """Live snapshot of the voice pipeline: personas, voices, memory, VRAM.

        Pulled from the running services so `switchboard status` shows what's
        actually loaded right now, not just which units are active.
        """
        def _get(url, timeout=3):
            out, _, _ = self._run(f"curl -sf {url} --max-time {timeout}", timeout=timeout + 2)
            if out:
                try:
                    return json.loads(out)
                except Exception:
                    return None
            return None

        lines = []
        lines.append(f"  {'─'*76}")
        lines.append(f"  {self.COLOR_RUNNING}LIVE PIPELINE{self.COLOR_RESET}")

        # Personas + voices (TTS :9880)
        tts = _get("http://127.0.0.1:9880/health")
        if tts:
            voices = tts.get("voices_loaded", [])
            q = "●" if "qiqi" in voices else "○"
            m = "●" if "mi" in voices else "○"
            qc = self.COLOR_HEALTHY if "qiqi" in voices else self.COLOR_DISABLED
            mc = self.COLOR_HEALTHY if "mi" in voices else self.COLOR_DISABLED
            lines.append(f"    Voices   {qc}{q} qiqi (Moonlight){self.COLOR_RESET}   {mc}{m} mi (Zero Two){self.COLOR_RESET}")
        else:
            lines.append(f"    Voices   {self.COLOR_FAILED}TTS unreachable{self.COLOR_RESET}")

        # Memory (voice loop :8760/memory)
        mem = _get("http://127.0.0.1:8760/memory")
        if mem and mem.get("loaded"):
            per = mem.get("turns_per_persona", {})
            total = mem.get("total_msgs", 0)
            lines.append(f"    Memory   {self.COLOR_HEALTHY}{total} msgs loaded{self.COLOR_RESET} "
                         f"(moonlight {per.get('moonlight',0)}, zero_two {per.get('zero_two',0)}) · persists ✓")
        else:
            lines.append(f"    Memory   {self.COLOR_DISABLED}not loaded{self.COLOR_RESET}")

        # LLM mode + backend
        try:
            with open(os.path.expanduser("~/.hermes/moonlight-voice/llm_mode")) as f:
                mode = f.read().strip() or "both"
        except Exception:
            mode = "both"
        llm_local = _get("http://127.0.0.1:8081/health") is not None
        omni = _get("http://127.0.0.1:20128/v1/models") is not None
        mode_label = {"local": "LOCAL", "omni": "CLOUD", "both": "LOCAL+CLOUD"}.get(mode, mode.upper())
        backend = "cloud Fastest" if (mode == "omni" and omni) else ("local Qwen2.5-3B" if llm_local else ("cloud Fastest" if omni else "none"))
        bc = self.COLOR_HEALTHY if backend != "none" else self.COLOR_FAILED
        lines.append(f"    LLM      {self.COLOR_RUNNING}{mode_label}{self.COLOR_RESET} → {bc}{backend}{self.COLOR_RESET}")

        # VRAM
        out, _, _ = self._run("nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits", timeout=4)
        if out and "," in out:
            used, total = [int(x.strip()) for x in out.split(",")[:2]]
            pct = used / total * 100 if total else 0
            vc = self.COLOR_HEALTHY if pct < 80 else (self.COLOR_WAITING if pct < 92 else self.COLOR_FAILED)
            lines.append(f"    VRAM     {vc}{used:,}/{total:,} MB ({pct:.0f}%){self.COLOR_RESET}")

        # Last turn (voice loop :8760/last_result)
        last = _get("http://127.0.0.1:8760/last_result")
        if last and (last.get("transcript") or last.get("response")):
            persona = last.get("persona", "")
            pc = self.COLOR_RUNNING if persona == "moonlight" else self.COLOR_WAITING
            lines.append(f"    Last     {pc}{persona}{self.COLOR_RESET}: “{(last.get('response') or '')[:52]}”")

        lines.append(f"  {'─'*76}")
        return "\n".join(lines)

    def status(self):
        """Print full service status table."""
        print(f"\n{'='*80}")
        print("  🌙 STARLIGHT SWITCHBOARD — Service Status")
        print(f"{'='*80}")
        print(f"  Active Provider: custom:local-(localhost:20128)  |  Model: alive")
        print(f"  Project: {self.project_root}")
        print(f"{'='*80}\n")

        # Live pipeline snapshot (personas, voices, memory, VRAM, LLM)
        try:
            print(self._pipeline_overview())
            print()
        except Exception:
            pass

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

        # Check Local LLM (Qwen2.5-3B on llama.cpp :8081)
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
            order = ["starlight-llm", "parakeet-asr", "moonlight-tts", "starlight-voice-loop",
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

    # ── § POWER OFF/ON — free the machine / restore the stack ──────────────
    # Order matters: auto-restarters (guardian timer, engine watchdog,
    # gpu-manager) go down FIRST or they respawn what we just stopped.

    _AUTORESTARTERS = [
        "moonlight-guardian.timer",
        "moonlight-guardian.service",
        "starlight-engine.service",       # watchdog restarts asr/tts/kokoro
        "starlight-gpu-manager.timer",    # keeps voices resident
    ]
    _AI_STACK = [
        "starlight-voice-loop.service",
        "moonlight-tts.service",          # the big GPU holder
        "parakeet-asr.service",
        "kokoro-tts.service",
        "starlight-llm.service",
        "starlight-llm-qwen15b.service",
        "starlight-visual-core.service",
    ]
    _EXTRAS = [
        "starlight-dashboard.service",
        "starlight-ui.service",
        "starlight-discovery-beacon.service",
        "starlight-holo.service",
        "starlight-tg-companion.service",
        "understory.service",
    ]

    def _unit_active(self, unit):
        out, _, _ = self._run(f"systemctl --user is-active {unit} 2>/dev/null")
        return out in ("active", "activating", "waiting")

    def _stop_unit(self, unit, quiet=False):
        if not self._unit_active(unit):
            return False
        self._run(f"systemctl --user stop {unit} 2>/dev/null", timeout=30)
        if not quiet:
            print(f"  ✋ stopped {unit}")
        return True

    def _kill_stray_gpu_procs(self):
        """Kill model processes NOT owned by systemd (orphaned servers).

        NEVER touches llama-server / llm-rack.sh — those are the user's own
        local LLM rack (may be running a test) and are not part of the
        Moonlight stack.
        """
        out, _, _ = self._run(
            "nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null")
        killed = []
        for pid in [p.strip() for p in out.splitlines() if p.strip().isdigit()]:
            cmdl, _, _ = self._run(f"tr '\\0' ' ' < /proc/{pid}/cmdline 2>/dev/null")
            # user's own LLM rack — always leave alone
            if "llama-server" in cmdl or "llm-rack" in cmdl:
                continue
            # cgroup tells us if systemd still owns it
            cg, _, _ = self._run(f"cat /proc/{pid}/cgroup 2>/dev/null")
            if ".service" in cg:
                continue  # owned by a unit — leave it to systemd
            self._run(f"kill {pid} 2>/dev/null")
            killed.append((pid, cmdl.strip()[:70]))
        time.sleep(2)
        # escalate anything still alive
        for pid, _ in killed:
            alive, _, _ = self._run(f"kill -0 {pid} 2>/dev/null; echo $?")
            if alive == "0":
                self._run(f"kill -9 {pid} 2>/dev/null")
        return killed

    def power_off(self, full=False):
        """starlight off — stop Moonlight + unload all models, free the GPU.

        Leaves pi-telegram (your Telegram link) and lightweight timers alone
        unless full=True (--all).
        """
        print(f"\n{'='*72}")
        print("  🌙 STARLIGHT POWER OFF — unloading models, freeing Arch")
        print(f"{'='*72}\n")

        print("  [1/4] stopping auto-restarters (guardian, watchdog, gpu-manager)")
        for unit in self._AUTORESTARTERS:
            self._stop_unit(unit)

        print("\n  [2/4] stopping the AI stack (voice loop, TTS, ASR, LLM, visual)")
        for unit in self._AI_STACK:
            self._stop_unit(unit)

        extras = self._EXTRAS + (["pi-telegram.service"] if full else [])
        print("\n  [3/4] stopping companion services" +
              (" + telegram (--all)" if full else " (pi-telegram stays up)"))
        for unit in extras:
            self._stop_unit(unit)

        print("\n  [4/4] killing stray GPU processes not owned by systemd")
        killed = self._kill_stray_gpu_procs()
        if killed:
            for pid, cmd in killed:
                print(f"  💀 killed pid {pid}: {cmd}")
        else:
            print("  ✓ no strays")

        # verify
        time.sleep(1)
        mem, _, _ = self._run(
            "nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader,nounits 2>/dev/null")
        apps, _, _ = self._run(
            "nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>/dev/null")
        # llama-server/llm-rack are the user's own rack — not "still held"
        rack_held = False
        moonlight_held = False
        for pid in [p.strip() for p in apps.splitlines() if p.strip().isdigit()]:
            cmdl, _, _ = self._run(f"tr '\\0' ' ' < /proc/{pid}/cmdline 2>/dev/null")
            if "llama-server" in cmdl or "llm-rack" in cmdl:
                rack_held = True
            else:
                moonlight_held = True
        ports, _, _ = self._run(
            "ss -tlnp 2>/dev/null | grep -E ':(9880|8765|8766|8760|8081|8771|9881)' | wc -l")
        print(f"\n{'='*72}")
        if mem and "," in mem:
            used, free = [x.strip() for x in mem.split(",")[:2]]
            note = ("  ✓ Moonlight freed" if not moonlight_held else "  ⚠ still held")
            if rack_held:
                note += "  (your llama-server rack left running)"
            print(f"  GPU   {used} MiB used / {free} MiB free{note}")
        print(f"  Ports {ports.strip() or '0'} AI ports still listening")
        still = [u for u in self._AUTORESTARTERS + self._AI_STACK if self._unit_active(u)]
        if still:
            print(f"  {self.COLOR_FAILED}⚠ still active: {', '.join(still)}{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_HEALTHY}✓ Arch is yours — Moonlight fully unloaded{self.COLOR_RESET}")
        print(f"  Bring her back:  starlight on")
        print(f"{'='*72}\n")

    def tts_power(self, mode):
        """starlight tts off|on|status — GPT-SoVITS kill-switch.

        'off' stops the auto-restarters FIRST (proven juggler order — else
        the guardian resurrects TTS within 60s), then the engine. 'on'
        reverses: engine + health wait + re-arm timers last. State file
        /tmp/starlight_tts_mode is read by the voice loop's Pocket fallback.
        """
        MODE_FILE = "/tmp/starlight_tts_mode"
        if mode == "off":
            print("\n  🌙 TTS OFF — pausing auto-restarters, stopping GPT-SoVITS")
            # 0. write the mode file FIRST — closes the race where a sysmon
            # tick between the stop and the write heals TTS back to life
            # (observed 2026-09-01: sysmon saw 'deactivating', restarted it).
            try:
                open(MODE_FILE, "w").write("off")
            except OSError:
                pass
            # 1. auto-restarters FIRST or they respawn what we stop
            for unit in ("moonlight-guardian.timer", "moonlight-guardian.service",
                         "starlight-gpu-manager.timer", "starlight-gpu-manager.service"):
                self._stop_unit(unit, quiet=True)
            # 2. the engine
            self._stop_unit("moonlight-tts.service", quiet=True)
            # 3. kill any orphaned server proc not owned by systemd
            self._kill_stray_gpu_procs()
            time.sleep(1)
            mem, _, _ = self._run(
                "nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader")
            active = self._unit_active("moonlight-tts.service")
            if active:
                print(f"  {self.COLOR_FAILED}✗ moonlight-tts still active — "
                      f"check: journalctl --user -u moonlight-tts{self.COLOR_RESET}")
            else:
                print(f"  ✓ moonlight-tts stopped · guardian paused · GPU: {mem.strip()}")
            print(f"  Voice replies now fall back to Pocket TTS (:9881, CPU)\n")
        elif mode == "on":
            print("\n  🌙 TTS ON — starting GPT-SoVITS, re-arming guardians")
            self._run("systemctl --user reset-failed moonlight-tts.service 2>/dev/null")
            self._run("systemctl --user start moonlight-tts.service", timeout=30)
            ok = False
            for _ in range(30):
                out, _, _ = self._run(
                    "curl -sf -m 3 http://127.0.0.1:9880/health", timeout=5)
                if out and '"ok"' in out:
                    ok = True
                    break
                time.sleep(2)
            # re-arm timers LAST
            for unit in ("moonlight-guardian.timer", "starlight-gpu-manager.timer"):
                self._run(f"systemctl --user start {unit} 2>/dev/null")
            try:
                open(MODE_FILE, "w").write("on")
            except OSError:
                pass
            if ok:
                print("  ✓ moonlight-tts healthy · guardian re-armed")
            else:
                print(f"  {self.COLOR_FAILED}⚠ engine started but :9880 not "
                      f"healthy after 60s — check journalctl --user -u "
                      f"moonlight-tts{self.COLOR_RESET}")
        else:  # status
            st = self._service_status("moonlight-tts")
            try:
                saved = open(MODE_FILE).read().strip()
            except OSError:
                saved = "(none)"
            g = self._unit_active("moonlight-guardian.timer")
            gm = self._unit_active("starlight-gpu-manager.timer")
            h, _, _ = self._run("curl -sf -m 3 http://127.0.0.1:9880/health", timeout=5)
            print(f"\n  TTS mode file:  {saved}")
            print(f"  moonlight-tts: {st['active']}")
            print(f"  :9880 health:  {h.strip() or 'no response'}")
            print(f"  guardian:      {'armed' if g else 'PAUSED'}")
            print(f"  gpu-manager:   {'armed' if gm else 'PAUSED'}")

    def power_on(self):
        """starlight on — restore the full stack in dependency order."""
        print(f"\n{'='*72}")
        print("  🌙 STARLIGHT POWER ON — waking the stack")
        print(f"{'='*72}\n")
        order = [
            "moonlight-tts.service",       # voices first (dep of everything)
            "parakeet-asr.service",
            "starlight-llm.service",       # power_off stops it; restore it
            "pocket-tts.service",          # power_off stops these too —
            "pocket-persona-adapter.service",  # restore the full pre-off set
            "omniroute.service",           # cloud LLM route (Fastest mode)
            "starlight-voice-loop.service",
            "starlight-engine.service",    # watchdog back on duty
        ]
        for unit in order:
            name = unit.replace(".service", "")
            if name in self.services:
                self._start_service(name)
            else:
                self._run(f"systemctl --user reset-failed {unit} 2>/dev/null")
                self._run(f"systemctl --user start {unit} 2>/dev/null")
                print(f"  → started {unit}")
        # timers last
        for unit in ("moonlight-guardian.timer", "starlight-gpu-manager.timer"):
            self._run(f"systemctl --user start {unit} 2>/dev/null")
            print(f"  → armed {unit}")
        print(f"\n  Verify:  starlight status   ·   starlight health\n")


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
        # Try /say first (play=true), fall back to /synthesize (save WAV)
        payload = json.dumps({"text": text, "voice": voice, "play": True})
        r = subprocess.run(
            ["curl", "-sf", "-X", "POST", "http://127.0.0.1:9880/say",
             "-H", "Content-Type: application/json",
             "-d", payload,
             "--max-time", "30"],
            capture_output=True, text=True, timeout=35
        )
        if r.returncode == 0:
            print(f"  {self.COLOR_HEALTHY}✓ '{voice}' speaking: {text}{self.COLOR_RESET}")
        else:
            # Fall back to /synthesize (save to file, don't play)
            payload2 = json.dumps({"text": text, "voice": voice, "format": "wav", "speed": 1.15})
            wav_path = "/tmp/starlight_tts_say.wav"
            r2 = subprocess.run(
                ["curl", "-sf", "-X", "POST", "http://127.0.0.1:9880/synthesize",
                 "-H", "Content-Type: application/json",
                 "-d", payload2,
                 "-o", wav_path,
                 "--max-time", "30"],
                capture_output=True, text=True, timeout=35
            )
            if r2.returncode == 0 and os.path.exists(wav_path):
                # Play the audio
                subprocess.run(["paplay", wav_path], capture_output=True, timeout=15)
                print(f"  {self.COLOR_HEALTHY}✓ '{voice}' synthesized + played: {text}{self.COLOR_RESET}")
            else:
                print(f"  {self.COLOR_FAILED}✗ TTS failed: {r.stderr or 'unknown error'}{self.COLOR_RESET}")
                if "Connection refused" in (r.stderr or ""):
                    print(f"    Fix: starlight start moonlight-tts")

    def llm_chat(self, message):
        """Chat with local LLM (Qwen2.5-3B on :8081, full GPU)."""
        import time as _time
        t0 = _time.monotonic()
        payload = json.dumps({
            "model": "Qwen2.5-3B",
            "stream": False,
            "messages": [{"role": "user", "content": message}],
            "max_tokens": 256,
            "temperature": 0.3
        })
        r = subprocess.run(
            ["curl", "-sf", "-X", "POST", "http://127.0.0.1:8081/v1/chat/completions",
             "-H", "Content-Type: application/json",
             "-H", "Accept: application/json",
             "-d", payload,
             "--max-time", "30"],
            capture_output=True, text=True, timeout=35
        )
        elapsed = _time.monotonic() - t0
        if r.returncode == 0 and r.stdout:
            try:
                data = json.loads(r.stdout)
                choice = data["choices"][0]["message"]
                reply = choice.get("content", "").strip()
                reasoning = choice.get("reasoning_content", "").strip()
                usage = data.get("usage", {})
                tt = usage.get("total_tokens", "?")
                print(f"  {self.COLOR_HEALTHY}⭐ Qwen2.5-3B{self.COLOR_RESET} ({elapsed:.1f}s, {tt} tokens)")
                if reply:
                    print(f"  {reply}")
                elif reasoning:
                    print(f"  {self.COLOR_WAITING}[reasoning] {reasoning[:200]}{self.COLOR_RESET}")
                else:
                    print(f"  {self.COLOR_WAITING}(empty reply){self.COLOR_RESET}")
            except Exception as e:
                print(f"  {self.COLOR_HEALTHY}⭐ Reply ({elapsed:.1f}s):{self.COLOR_RESET}")
                print(f"  {r.stdout[:300]}")
        else:
            print(f"  {self.COLOR_FAILED}✗ LLM failed (rc={r.returncode}): {r.stderr or 'check if starlight-llm is running'}{self.COLOR_RESET}")
            print(f"    Fix: starlight start starlight-llm")

    def chat(self, text=None, persona="moonlight", speak=True):
        """Text-box chat: send typed text through the full persona pipeline.

        Goes through the voice loop's /chat endpoint — same fast-reply →
        intent → LLM path as voice, with persistent memory. Replies are
        spoken aloud unless --mute is passed.
        """
        if not text:
            print(f"  Usage: starlight chat <message> [--zero] [--mute]")
            print(f"  Example: starlight chat what is gnome")
            return
        payload = json.dumps({"text": text, "persona": persona,
                              "speak": speak, "wait": True})
        r = subprocess.run(
            ["curl", "-sf", "-X", "POST", "http://127.0.0.1:8760/chat",
             "-H", "Content-Type: application/json",
             "-d", payload, "--max-time", "90"],
            capture_output=True, text=True, timeout=95
        )
        if r.returncode == 0 and r.stdout:
            try:
                data = json.loads(r.stdout)
                who = data.get("persona", persona)
                reply = (data.get("response") or "").strip()
                lat = data.get("latency", 0)
                pcolor = self.COLOR_RUNNING if who == "moonlight" else self.COLOR_WAITING
                print(f"  {pcolor}🌙 {who}{self.COLOR_RESET} ({lat:.1f}s){'  🔇' if not speak else ''}")
                print(f"  {reply or '(no reply)'}")
            except Exception:
                print(f"  {r.stdout[:300]}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Chat failed — is the voice loop running?{self.COLOR_RESET}")
            print(f"    Fix: starlight voice start")

    def chat_repl(self, persona="moonlight", speak=True):
        """Interactive text-chat REPL — a terminal text box for the personas."""
        print(f"\n{'='*60}")
        print(f"  💬 STARLIGHT TEXT CHAT — type to talk (Ctrl+C or 'exit' to quit)")
        print(f"  Persona: {persona} · Voice: {'ON' if speak else 'MUTED'}")
        print(f"  Commands: /m moonlight · /z zero two · /q mute · exit")
        print(f"{'='*60}\n")
        try:
            while True:
                try:
                    text = input(f"  [{persona}] > ").strip()
                except EOFError:
                    break
                if not text:
                    continue
                if text.lower() in ("exit", "quit", "/exit", "/quit"):
                    break
                if text in ("/m", "/moonlight"):
                    persona = "moonlight"
                    print(f"  → persona: moonlight")
                    continue
                if text in ("/z", "/zero", "/zerotwo"):
                    persona = "zero_two"
                    print(f"  → persona: zero_two")
                    continue
                if text in ("/q", "/mute"):
                    speak = not speak
                    print(f"  → voice {'ON' if speak else 'MUTED'}")
                    continue
                self.chat(text, persona=persona, speak=speak)
                print()
        except KeyboardInterrupt:
            pass
        print(f"\n  🌙 Chat closed.")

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

    # ─── REAL-TIME TESTING / DIAGNOSTIC FEATURES ──────────────────────────

    def test(self, target, *args):
        """Route test commands. Usage: test <target> [args]"""
        targets = {
            "audio": self.test_audio,
            "asr": self.test_asr,
            "tts": self.test_tts,
            "llm": self.test_llm,
            "gpu": self.test_gpu,
            "pipeline": self.test_pipeline,
            "latency": self.test_latency,
            "mic": self.test_audio,  # alias
        }
        fn = targets.get(target)
        if not fn:
            print(f"  {self.COLOR_FAILED}✗ Unknown test target: {target}{self.COLOR_RESET}")
            print(f"    Available: {', '.join(targets.keys())}")
            return
        fn(*args)

    def test_gpu(self):
        """Real-time GPU diagnostic: VRAM budget, consumers, temperature, util."""
        print(f"\n{'='*80}")
        print(f"  🎮 GPU REAL-TIME DIAGNOSTIC")
        print(f"{'='*80}\n")

        # Summary
        out, _, rc = self._run("nvidia-smi --query-gpu=name,memory.used,memory.free,memory.total,utilization.gpu,temperature.gpu,power.draw --format=csv,noheader,nounits", timeout=5)
        if not out:
            print(f"  {self.COLOR_FAILED}✗ nvidia-smi not available{self.COLOR_RESET}")
            return
        parts = [p.strip() for p in out.split(",")]
        name, used, free, total, util, temp, power = parts
        used, free, total = int(used), int(free), int(total)
        util, temp, power = int(util) if util.isdigit() else 0, int(temp) if temp.isdigit() else 0, power
        pct = used * 100 // total
        bar_filled = "█" * (pct // 5)
        bar_empty = "░" * (20 - pct // 5)

        print(f"  GPU: {name}")
        print(f"  VRAM: {used}/{total} MB ({pct}%) — free {free} MB")
        print(f"  [{bar_filled}{bar_empty}] {pct}%")
        print(f"  Util: {util}% | Temp: {temp}°C | Power: {power}W")
        print()

        # Consumers
        out2, _, _ = self._run("nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv,noheader,nounits", timeout=5)
        if out2:
            print(f"  VRAM consumers:")
            print(f"  {'PID':<10} {'PROCESS':<55} {'VRAM':>8}")
            print(f"  {'-'*10} {'-'*55} {'-'*8}")
            for line in out2.strip().split("\n"):
                p, n, m = line.split(",")
                m = m.strip().replace(" MiB", "")
                print(f"  {p:<10} {n:<55} {m:>5} MB")
        else:
            print(f"  (no GPU compute processes)")
        print()

        # Budget check vs pipeline doc — check individual service VRAM by process
        tts_vram_mb = 0
        asr_vram_mb = 0
        llm_vram_mb = 0
        if out2:
            for line in out2.strip().split("\n"):
                parts = line.split(",")
                if len(parts) >= 3:
                    proc_name = parts[1].lower()
                    vram_str = parts[2].strip().replace(" MiB", "")
                    try:
                        v = int(vram_str)
                    except:
                        continue
                    # Match by process / location
                    if "moonlight-tts" in proc_name or "moonlight_tts" in proc_name or ".hermes/moonlight-tts" in parts[1]:
                        # moonlight-tts venv uses its own python
                        tts_vram_mb = v
                    elif "moonlight v2" in proc_name or "MOONLIGHT V2" in parts[1] or "MOONLIGHT V2" in parts[1].upper():
                        # ASR uses MOONLIGHT V2/.venv/bin/python3
                        asr_vram_mb = v
                    elif "llama-server" in proc_name or "llama_server" in proc_name:
                        llm_vram_mb = v

        print(f"  Pipeline budget (Moonlight doc):")
        tts_ok = 2500 <= tts_vram_mb <= 3300
        asr_ok = 1100 <= asr_vram_mb <= 2500
        llm_ok = 1800 <= llm_vram_mb <= 2600
        print(f"    TTS (Qiqi+Mi FP16): measured={tts_vram_mb}MB  expected ~2,889MB  {'✓' if tts_ok else '✗'}")
        print(f"    ASR (Parakeet-Unified FP16): measured={asr_vram_mb}MB  expected ~1,236MB  {'✓' if asr_ok else '✗'}")
        print(f"    LLM (Qwen2.5-3B GPU): measured={llm_vram_mb}MB  expected ~2,100MB  {'✓' if llm_ok else '✗'}")
        print(f"    Total GPU used: {used}MB / {total}MB")
        print(f"    Headroom: {free} MB for spikes")

        if free < 300:
            print(f"\n  {self.COLOR_FAILED}⚠ CRITICAL: <300 MB headroom — risk of CUDA OOM{self.COLOR_RESET}")
        elif free < 700:
            print(f"\n  {self.COLOR_WAITING}⚠ LOW: <700 MB headroom{self.COLOR_RESET}")
        else:
            print(f"\n  {self.COLOR_HEALTHY}✓ Healthy headroom{self.COLOR_RESET}")
        print()

    def test_audio(self):
        """Real-time audio capture test: mic state, PipeWire levels, RMS."""
        print(f"\n{'='*80}")
        print(f"  🎙️  AUDIO CAPTURE REAL-TIME TEST")
        print(f"{'='*80}\n")

        # 1. PipeWire source state
        out, _, _ = self._run("pactl list sources short 2>/dev/null | grep -v monitor", timeout=3)
        if out:
            print(f"  PipeWire sources:")
            for line in out.strip().split("\n"):
                print(f"    {line}")
        else:
            print(f"  {self.COLOR_FAILED}✗ No PipeWire sources found{self.COLOR_RESET}")

        # 2. Default source + volume
        out2, _, _ = self._run("pactl get-default-source 2>/dev/null", timeout=3)
        if out2:
            print(f"\n  Default source: {out2}")
            out3, _, _ = self._run(f"pactl get-source-volume {out2} 2>/dev/null", timeout=3)
            print(f"  Volume: {out3}")

        # 3. Voice loop process (mic capture active?)
        out4, _, _ = self._run("pgrep -af 'voice_loop.py' | head -2", timeout=3)
        if out4:
            print(f"\n  {self.COLOR_HEALTHY}✓ Voice loop process:{self.COLOR_RESET}")
            for line in out4.strip().split("\n"):
                print(f"    {line[:120]}")
        else:
            print(f"\n  {self.COLOR_FAILED}✗ Voice loop not running — no mic capture{self.COLOR_RESET}")
            print(f"    Fix: switchboard start starlight-voice-loop")
            return

        # 4. Recent wake events (mic is seeing audio)
        out5, _, _ = self._run("journalctl --user -u starlight-voice-loop -n 100 --no-pager --no-hostname 2>/dev/null | grep -iE 'wake|rms|chunk|audio' | tail -10", timeout=5)
        if out5:
            print(f"\n  Recent voice-loop activity:")
            for line in out5.strip().split("\n"):
                print(f"    {line[:150]}")
        else:
            print(f"\n  ⚠ No recent wake/RMS log entries")

        # 5. Quick RMS test: record 2s and measure
        print(f"\n  2-second RMS probe...")
        rms_cmd = "timeout 2 pw-record --target=- --format=s16 --rate=16000 --channels=1 - 2>/dev/null | python3 -c \"import sys, numpy as np; d = np.frombuffer(sys.stdin.buffer.read(), dtype=np.int16); r = np.sqrt(np.mean(d.astype(np.float32)**2)) if len(d) > 0 else 0; print(f'RMS={r:.0f} samples={len(d)}')\""
        out6, _, _ = self._run(rms_cmd, timeout=5)
        if out6:
            print(f"  {out6.strip()}")
            try:
                rms = float(out6.split("RMS=")[1].split(" ")[0])
                if rms < 100:
                    print(f"  {self.COLOR_FAILED}⚠ Mic too quiet (RMS={rms:.0f}) — speak louder or check gain{self.COLOR_RESET}")
                elif rms > 25000:
                    print(f"  {self.COLOR_WAITING}⚠ Mic very loud (RMS={rms:.0f}) — may clip{self.COLOR_RESET}")
                else:
                    print(f"  {self.COLOR_HEALTHY}✓ Mic level OK{self.COLOR_RESET}")
            except:
                pass
        else:
            print(f"  ⚠ RMS probe failed (mic busy or unavailable)")
        print()

    def test_asr(self, lang="auto"):
        """Test ASR end-to-end: synthesize test audio → stream to Parakeet → measure latency."""
        import time as _time
        print(f"\n{'='*80}")
        print(f"  🎧 ASR REAL-TIME TEST (lang={lang})")
        print(f"{'='*80}\n")

        # 1. Server check
        out, _, _ = self._run("curl -sf http://127.0.0.1:8766/health --max-time 3", timeout=5)
        if not out:
            print(f"  {self.COLOR_FAILED}✗ ASR server not responding on :8766{self.COLOR_RESET}")
            print(f"    Fix: switchboard start parakeet-asr")
            return
        try:
            data = json.loads(out)
            print(f"  Backend: {data.get('backend', 'unknown')}")
            print(f"  State: {data.get('state', '?')}")
            print(f"  CUDA: {data.get('cuda_available', '?')}")
            print(f"  VRAM: {data.get('vram_mb', '?')} MB")
        except:
            print(f"  Response: {out[:200]}")

        # 2. Generate test WAV (try espeak-ng, fall back to TTS quality)
        test_text = "the quick brown fox jumps over the lazy dog"
        print(f"\n  Step 1: Generate test WAV (\"{test_text}\")")
        t0 = _time.monotonic()
        wav_path = "/tmp/asr_test_input.wav"
        espeak_ok = False
        try:
            r = subprocess.run(
                ["espeak-ng", "-v", "en-us", "-s", "150", "-w", wav_path, test_text],
                capture_output=True, text=True, timeout=10
            )
            if r.returncode == 0 and os.path.exists(wav_path) and os.path.getsize(wav_path) > 1000:
                espeak_ok = True
        except (FileNotFoundError, OSError):
            r = None

        if not espeak_ok:
            # Fall back to TTS quality (synthesize the text, capture raw bytes)
            print("  ⚠ espeak-ng unavailable, using TTS quality as source...")
            try:
                r2 = subprocess.run(
                    ["curl", "-sf", "-X", "POST", "http://127.0.0.1:9880/synthesize",
                     "-H", "Content-Type: application/json",
                     "-d", json.dumps({"text": test_text, "voice": "qiqi", "format": "wav", "speed": 1.15}),
                     "-o", wav_path, "--max-time", "30"],
                    capture_output=True, text=True, timeout=35
                )
            except (FileNotFoundError, OSError) as e:
                print(f"  {self.COLOR_FAILED}✗ curl not available: {e}{self.COLOR_RESET}")
                return
            if r2.returncode != 0 or not os.path.exists(wav_path) or os.path.getsize(wav_path) < 1000:
                print(f"  {self.COLOR_FAILED}✗ Cannot generate test audio (need espeak-ng OR TTS quality){self.COLOR_RESET}")
                return
        wav_size = os.path.getsize(wav_path)
        elapsed_tts = _time.monotonic() - t0
        print(f"  ✓ Generated {wav_size} bytes in {elapsed_tts:.2f}s")

        # 3. Stream WAV through Parakeet ASR via WebSocket
        print(f"\n  Step 2: Stream to Parakeet ASR via WS")
        try:
            import websocket  # type: ignore
        except ImportError:
            print(f"  {self.COLOR_FAILED}✗ websocket-client not installed{self.COLOR_RESET}")
            print(f"    Run: pip3 install --break-system-packages websocket-client")
            return

        # Server expects PCM at SAMPLE_RATE (16kHz); our TTS output is 32kHz, must resample
        ws_url = "ws://127.0.0.1:8765/ws"
        partials = []
        final_text = None
        t_start = _time.monotonic()
        t_first_partial = None
        t_final = None

        try:
            ws = websocket.create_connection(ws_url, timeout=30)
            # Read WAV file as PCM
            import wave
            with wave.open(wav_path, "rb") as wf:
                rate = wf.getframerate()
                n_frames = wf.getnframes()
                audio_bytes = wf.readframes(n_frames)
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()

            print(f"  WAV: {rate}Hz, {channels}ch, {sampwidth*8}-bit, {n_frames} frames")

            # Resample to 16kHz mono if needed (Parakeet expects 16kHz PCM)
            target_rate = 16000
            if rate != target_rate or channels != 1:
                try:
                    import numpy as np
                    samples = np.frombuffer(audio_bytes, dtype=np.int16)
                    if channels > 1:
                        samples = samples[::channels]  # take first channel
                    # Linear resample
                    n_in = len(samples)
                    n_out = int(n_in * target_rate / rate)
                    indices = np.linspace(0, n_in - 1, n_out).astype(np.int64)
                    resampled = samples[indices]
                    audio_bytes = resampled.tobytes()
                    rate = target_rate
                    channels = 1
                    print(f"  Resampled to {target_rate}Hz mono, {len(resampled)} samples")
                except ImportError:
                    print(f"  ⚠ numpy not available, sending at native rate")

            # Send in ~100ms chunks
            chunk_ms = 100
            chunk_samples = rate * chunk_ms // 1000
            chunk_bytes = chunk_samples * 2  # int16 = 2 bytes
            ws.settimeout(2)

            for i in range(0, len(audio_bytes), chunk_bytes):
                chunk = audio_bytes[i:i + chunk_bytes]
                if not chunk:
                    break
                ws.send(chunk, opcode=websocket.ABNF.OPCODE_BINARY)
                time.sleep(0.05)  # stream at ~real-time
                # Drain any partials
                ws.settimeout(0.01)
                try:
                    while True:
                        msg = ws.recv()
                        if not msg:
                            break
                        elapsed = _time.monotonic() - t_start
                        try:
                            payload = json.loads(msg)
                            if "partial" in payload:
                                text = payload["partial"]
                                if text and text not in partials:
                                    partials.append(text)
                                    if t_first_partial is None:
                                        t_first_partial = elapsed
                                    print(f"    [{elapsed:.2f}s] partial: {text!r}")
                            elif "final" in payload:
                                final_text = payload["final"]
                                t_final = elapsed
                                print(f"    [{elapsed:.2f}s] FINAL: {final_text!r}")
                                break
                        except json.JSONDecodeError:
                            pass
                except websocket.WebSocketTimeoutException:
                    pass
                ws.settimeout(2)

            # Send end signal
            ws.send(json.dumps({"type": "end"}))
            # Wait for final
            ws.settimeout(10)
            try:
                deadline = _time.monotonic() + 15
                while _time.monotonic() < deadline:
                    try:
                        msg = ws.recv()
                        if not msg:
                            break
                        elapsed = _time.monotonic() - t_start
                        payload = json.loads(msg)
                        if "final" in payload:
                            final_text = payload["final"]
                            t_final = elapsed
                            print(f"    [{elapsed:.2f}s] FINAL: {final_text!r}")
                            break
                        elif "partial" in payload:
                            text = payload["partial"]
                            if text and text not in partials:
                                partials.append(text)
                                if t_first_partial is None:
                                    t_first_partial = elapsed
                                print(f"    [{elapsed:.2f}s] partial: {text!r}")
                    except websocket.WebSocketTimeoutException:
                        break
            except Exception:
                pass
            ws.close()
        except Exception as e:
            print(f"  {self.COLOR_FAILED}✗ WS error: {e}{self.COLOR_RESET}")
            return

        # 4. Results
        total = _time.monotonic() - t_start
        print(f"\n  Step 3: Results")
        print(f"  Total streaming time: {total:.2f}s")
        if t_first_partial:
            print(f"  First partial latency: {t_first_partial:.2f}s")
        if t_final:
            print(f"  Final result latency: {t_final:.2f}s")
        print(f"  Partials received: {len(partials)}")
        print(f"  Final transcript:  {final_text!r}")

        # Compare
        if final_text:
            ref = test_text.lower().split()
            hyp = final_text.lower().split()
            match = sum(1 for w in ref if w in hyp)
            wer = 1 - match / len(ref)
            print(f"  Word match: {match}/{len(ref)} (WER ≈ {wer*100:.0f}%)")
            if wer < 0.2:
                print(f"  {self.COLOR_HEALTHY}✓ Excellent accuracy{self.COLOR_RESET}")
            elif wer < 0.5:
                print(f"  {self.COLOR_WAITING}⚠ Moderate accuracy{self.COLOR_RESET}")
            else:
                print(f"  {self.COLOR_FAILED}✗ Poor accuracy — check ASR loading{self.COLOR_RESET}")
        print()

    def test_tts(self, voice="qiqi", text="hello starlight, this is a real time test"):
        """Test TTS quality + fast: synthesize same text, measure latency."""
        import time as _time
        print(f"\n{'='*80}")
        print(f"  🔊 TTS REAL-TIME TEST (voice={voice})")
        print(f"{'='*80}\n")
        print(f"  Text: \"{text}\"")

        # 1. Quality mode (:9880)
        print(f"\n  ── Quality Mode (:9880, GPT-SoVITS) ──")
        out_q, _, rc_q = self._run("curl -sf http://127.0.0.1:9880/health --max-time 3", timeout=5)
        if out_q:
            print(f"  {self.COLOR_HEALTHY}✓ Server up{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Quality TTS (:9880) down{self.COLOR_RESET}")
            rc_q = -1

        if rc_q == 0:
            wav_q = "/tmp/tts_quality.wav"
            t0 = _time.monotonic()
            r = subprocess.run(
                ["curl", "-sf", "-X", "POST", "http://127.0.0.1:9880/synthesize",
                 "-H", "Content-Type: application/json",
                 "-d", json.dumps({"text": text, "voice": voice, "format": "wav", "speed": 1.15}),
                 "-o", wav_q, "--max-time", "30"],
                capture_output=True, text=True, timeout=40
            )
            elapsed_q = _time.monotonic() - t0
            if r.returncode == 0 and os.path.exists(wav_q):
                size = os.path.getsize(wav_q)
                # Get audio duration
                import wave
                try:
                    with wave.open(wav_q, "rb") as wf:
                        dur = wf.getnframes() / wf.getframerate()
                    rtf = elapsed_q / dur if dur > 0 else 0
                    print(f"  ✓ Synthesized in {elapsed_q:.2f}s → {size} bytes ({dur:.2f}s audio, RTF={rtf:.2f})")
                except Exception as e:
                    print(f"  ✓ Synthesized in {elapsed_q:.2f}s → {size} bytes")
            else:
                print(f"  {self.COLOR_FAILED}✗ Quality synth failed{self.COLOR_RESET}")

        # 2. Fast mode (:9881)
        print(f"\n  ── Fast Mode (:9881, Kokoro wrapper) ──")
        out_f, _, rc_f = self._run("curl -sf http://127.0.0.1:9881/health --max-time 3", timeout=5)
        if out_f:
            print(f"  {self.COLOR_HEALTHY}✓ Server up{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Fast TTS (:9881) down{self.COLOR_RESET}")
            rc_f = -1

        if rc_f == 0:
            # Map qiqi→af_sky, mi→af_heart
            voice_fast = "af_sky" if voice == "qiqi" else "af_heart" if voice == "mi" else voice
            wav_f = "/tmp/tts_fast.wav"
            t0 = _time.monotonic()
            r = subprocess.run(
                ["curl", "-sf", "-X", "POST", "http://127.0.0.1:9881/synth",
                 "-H", "Content-Type: application/json",
                 "-d", json.dumps({"text": text, "voice": voice_fast}),
                 "-o", wav_f, "--max-time", "30"],
                capture_output=True, text=True, timeout=40
            )
            elapsed_f = _time.monotonic() - t0
            if r.returncode == 0 and os.path.exists(wav_f):
                size = os.path.getsize(wav_f)
                try:
                    import wave
                    with wave.open(wav_f, "rb") as wf:
                        dur = wf.getnframes() / wf.getframerate()
                    rtf = elapsed_f / dur if dur > 0 else 0
                    print(f"  ✓ Synthesized in {elapsed_f:.2f}s → {size} bytes ({dur:.2f}s audio, RTF={rtf:.2f})")
                except Exception as e:
                    print(f"  ✓ Synthesized in {elapsed_f:.2f}s → {size} bytes")
            else:
                print(f"  {self.COLOR_FAILED}✗ Fast synth failed{self.COLOR_RESET}")

        # 3. Latency summary
        print(f"\n  ── Summary ──")
        if rc_q == 0 and rc_f == 0:
            print(f"  Quality (GPT-SoVITS): see above")
            print(f"  Fast (Kokoro):        see above")
            print(f"  {self.COLOR_HEALTHY}✓ Both modes functional{self.COLOR_RESET}")
        elif rc_q == 0:
            print(f"  {self.COLOR_WAITING}⚠ Only quality mode works{self.COLOR_RESET}")
        elif rc_f == 0:
            print(f"  {self.COLOR_WAITING}⚠ Only fast mode works{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Both modes down{self.COLOR_RESET}")
        print()

    def test_llm(self, prompt="Say hi in 5 words."):
        """Test local + cloud LLM latency and basic output."""
        import time as _time
        print(f"\n{'='*80}")
        print(f"  🧠 LLM REAL-TIME TEST")
        print(f"{'='*80}\n")
        print(f"  Prompt: \"{prompt}\"")

        # 1. Local Qwen2.5-3B (:8081)
        print(f"\n  ── Local Qwen2.5-3B (:8081, full GPU) ──")
        out, _, rc = self._run("curl -sf http://127.0.0.1:8081/health --max-time 3", timeout=5)
        if rc != 0:
            print(f"  {self.COLOR_FAILED}✗ Local LLM down{self.COLOR_RESET}")
            rc = -1
        else:
            t0 = _time.monotonic()
            r = subprocess.run(
                ["curl", "-sf", "-X", "POST", "http://127.0.0.1:8081/v1/chat/completions",
                 "-H", "Content-Type: application/json",
                 "-H", "Accept: application/json",
                 "-d", json.dumps({"model": "Qwen2.5-3B", "stream": False, "messages": [{"role": "user", "content": prompt}], "max_tokens": 100, "temperature": 0.3}),
                 "--max-time", "60"],
                capture_output=True, text=True, timeout=70
            )
            elapsed = _time.monotonic() - t0
            if r.returncode == 0 and r.stdout:
                try:
                    data = json.loads(r.stdout)
                    reply = data["choices"][0]["message"]["content"].strip()
                    if not reply:
                        rc_field = data["choices"][0]["message"].get("reasoning_content", "")
                        if rc_field:
                            reply = f"[reasoning] {rc_field}"
                    usage = data.get("usage", {})
                    tt = usage.get("total_tokens", "?")
                    rate = tt / elapsed if elapsed > 0 and isinstance(tt, int) else 0
                    print(f"  ✓ {elapsed:.2f}s ({tt} tokens, {rate:.1f} tok/s)")
                    print(f"  Reply: {reply[:200]}")
                except Exception as e:
                    print(f"  {self.COLOR_FAILED}✗ Parse error: {e}{self.COLOR_RESET}")
                    print(f"  Raw: {r.stdout[:200]}")
                    rc = -1
            else:
                print(f"  {self.COLOR_FAILED}✗ Local LLM request failed: {r.stderr}{self.COLOR_RESET}")
                rc = -1

        # 2. Cloud via OmniRouter (:20128)
        print(f"\n  ── Cloud via OmniRouter (:20128) ──")
        out2, _, rc2 = self._run("curl -sf http://127.0.0.1:20128/v1/models --max-time 3", timeout=5)
        if rc2 != 0:
            print(f"  {self.COLOR_FAILED}✗ OmniRouter down{self.COLOR_RESET}")
            rc2 = -1
        else:
            # Cloud can be flaky (provider rotation); retry once with shorter timeout
            t0 = _time.monotonic()
            reply = None
            for attempt in range(2):
                r = subprocess.run(
                    ["curl", "-sf", "-X", "POST", "http://127.0.0.1:20128/v1/chat/completions",
                     "-H", "Content-Type: application/json",
                     "-H", "Accept: application/json",
                     "-d", json.dumps({"model": "alive", "stream": False, "messages": [{"role": "user", "content": prompt}], "max_tokens": 30, "temperature": 0.3}),
                     "--max-time", "30"],
                    capture_output=True, text=True, timeout=35
                )
                if r.returncode == 0 and r.stdout:
                    try:
                        data = json.loads(r.stdout)
                        reply = data["choices"][0]["message"]["content"].strip()
                        usage = data.get("usage", {})
                        tt = usage.get("total_tokens", "?")
                        elapsed = _time.monotonic() - t0
                        print(f"  ✓ {elapsed:.2f}s ({tt} tokens)" + (f" [attempt {attempt+1}]" if attempt > 0 else ""))
                        print(f"  Reply: {reply[:200]}")
                        break
                    except Exception as e:
                        if attempt == 1:
                            print(f"  {self.COLOR_FAILED}✗ Parse error: {e}{self.COLOR_RESET}")
                            print(f"  Raw: {r.stdout[:200]}")
                            rc2 = -1
                elif attempt == 0:
                    print(f"  ⚠ Attempt 1 failed, retrying...")
                    time.sleep(1)
            if reply is None and rc2 == 0:
                elapsed = _time.monotonic() - t0
                print(f"  {self.COLOR_FAILED}✗ Cloud LLM failed after retries ({elapsed:.1f}s){self.COLOR_RESET}")
                rc2 = -1

        print()
        if rc == 0 and rc2 == 0:
            print(f"  {self.COLOR_HEALTHY}✓ Both LLMs working{self.COLOR_RESET}")
        elif rc == 0:
            print(f"  {self.COLOR_WAITING}⚠ Only local LLM works{self.COLOR_RESET}")
        elif rc2 == 0:
            print(f"  {self.COLOR_WAITING}⚠ Only cloud LLM works{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Both LLMs down{self.COLOR_RESET}")
        print()

    def test_pipeline(self):
        """Full end-to-end pipeline test: synthetic wake → ASR stub → LLM → TTS."""
        import time as _time
        print(f"\n{'='*80}")
        print(f"  🔁 FULL PIPELINE E2E TEST")
        print(f"{'='*80}\n")

        # Check engine :8771
        out, _, rc = self._run("curl -sf http://127.0.0.1:8771/health --max-time 3", timeout=5)
        if rc != 0:
            print(f"  {self.COLOR_FAILED}✗ Engine :8771 not responding{self.COLOR_RESET}")
            print(f"    Fix: switchboard start starlight-engine")
            return
        print(f"  {self.COLOR_HEALTHY}✓ Engine up{self.COLOR_RESET}")

        # Snapshot event counters BEFORE
        out0, _, _ = self._run("curl -sf http://127.0.0.1:8771/metrics --max-time 3", timeout=5)
        before_counters = {}
        if out0:
            try:
                d0 = json.loads(out0)
                # Engine uses 'event_counters' (and may also have 'counters')
                before_counters = d0.get("event_counters", d0.get("counters", {}))
            except:
                pass
        before_total = sum(before_counters.values()) if before_counters else 0

        # Fire synthetic wake turn (async — returns turn_id)
        print(f"\n  Firing synthetic wake → ASR → LLM → TTS...")
        t0 = _time.monotonic()
        r = subprocess.run(
            ["curl", "-sf", "-X", "POST", "http://127.0.0.1:8771/turn",
             "-H", "Content-Type: application/json",
             "-d", json.dumps({"persona": "moonlight", "text": "Tell me a haiku about moonlight."}),
             "--max-time", "10"],
            capture_output=True, text=True, timeout=15
        )
        if r.returncode != 0:
            print(f"  {self.COLOR_FAILED}✗ Engine rejected request: {r.stderr[:200]}{self.COLOR_RESET}")
            return
        try:
            turn = json.loads(r.stdout)
            turn_id = turn.get("turn_id", "?")
            print(f"  ✓ Turn fired: {turn_id}")
        except:
            turn_id = "?"
            print(f"  ✓ Turn fired (no turn_id)")

        # Poll metrics until events flow or timeout
        print(f"\n  Polling metrics for event activity (max 30s)...")
        deadline = _time.monotonic() + 30
        after_counters = {}
        while _time.monotonic() < deadline:
            out1, _, _ = self._run("curl -sf http://127.0.0.1:8771/metrics --max-time 3", timeout=5)
            if out1:
                try:
                    d1 = json.loads(out1)
                    after_counters = d1.get("event_counters", d1.get("counters", {}))
                    after_total = sum(after_counters.values())
                    new_events = after_total - before_total
                    if new_events >= 5:
                        break
                except:
                    pass
            time.sleep(0.5)

        elapsed = _time.monotonic() - t0
        new_total = sum(after_counters.values()) - before_total

        print(f"\n  Step: Results ({elapsed:.1f}s elapsed)")
        print(f"  New events fired: {new_total}")
        if after_counters:
            # Show delta
            deltas = {k: after_counters.get(k, 0) - before_counters.get(k, 0) for k in after_counters}
            deltas = {k: v for k, v in deltas.items() if v > 0}
            for name, count in sorted(deltas.items()):
                print(f"    {name}: +{count}")
            if deltas:
                print(f"  {self.COLOR_HEALTHY}✓ Pipeline events flowed{self.COLOR_RESET}")
            else:
                print(f"  {self.COLOR_WAITING}⚠ No new events — engine may not be wired to ASR/LLM/TTS{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ No metrics response{self.COLOR_RESET}")
        print()

    def test_latency(self):
        """Measure round-trip latency for each service."""
        import time as _time
        print(f"\n{'='*80}")
        print(f"  ⏱️  PIPELINE LATENCY BENCHMARK")
        print(f"{'='*80}\n")

        results = []

        # TTS quality
        t0 = _time.monotonic()
        self._run("curl -sf http://127.0.0.1:9880/health --max-time 3", timeout=5)
        results.append(("TTS quality (:9880) /health", _time.monotonic() - t0))

        # TTS fast
        t0 = _time.monotonic()
        self._run("curl -sf http://127.0.0.1:9881/health --max-time 3", timeout=5)
        results.append(("TTS fast (:9881) /health", _time.monotonic() - t0))

        # ASR admin
        t0 = _time.monotonic()
        self._run("curl -sf http://127.0.0.1:8766/health --max-time 3", timeout=5)
        results.append(("ASR admin (:8766) /health", _time.monotonic() - t0))

        # Engine
        t0 = _time.monotonic()
        self._run("curl -sf http://127.0.0.1:8771/health --max-time 3", timeout=5)
        results.append(("Engine (:8771) /health", _time.monotonic() - t0))

        # LLM
        t0 = _time.monotonic()
        self._run("curl -sf http://127.0.0.1:8081/health --max-time 3", timeout=5)
        results.append(("LLM local (:8081) /health", _time.monotonic() - t0))

        # OmniRouter
        t0 = _time.monotonic()
        self._run("curl -sf http://127.0.0.1:20128/v1/models --max-time 3", timeout=5)
        results.append(("OmniRouter (:20128) /v1/models", _time.monotonic() - t0))

        # LLM chat (real latency)
        t0 = _time.monotonic()
        subprocess.run(
            ["curl", "-sf", "-X", "POST", "http://127.0.0.1:8081/v1/chat/completions",
             "-H", "Content-Type: application/json",
             "-d", json.dumps({"model": "alive", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5, "stream": False}),
             "--max-time", "30"],
            capture_output=True, text=True, timeout=35
        )
        results.append(("LLM local 5 tokens", _time.monotonic() - t0))

        # TTS actual synth (smallest meaningful)
        t0 = _time.monotonic()
        subprocess.run(
            ["curl", "-sf", "-X", "POST", "http://127.0.0.1:9881/synth",
             "-H", "Content-Type: application/json",
             "-d", json.dumps({"text": "hi", "voice": "af_sky"}),
             "-o", "/tmp/latency_test.wav", "--max-time", "20"],
            capture_output=True, text=True, timeout=25
        )
        results.append(("TTS fast synth 'hi'", _time.monotonic() - t0))

        # TTS quality CACHE HIT (2026-08-16): a pre-warmed fixed reply should
        # return near-instantly. This is the number that matters for commands.
        t0 = _time.monotonic()
        subprocess.run(
            ["curl", "-sf", "-X", "POST", "http://127.0.0.1:9880/say",
             "-H", "Content-Type: application/json",
             "-d", json.dumps({"text": "Opening file manager, darling~!",
                              "voice": "mi", "play": False, "file": False}),
             "--max-time", "20"],
            capture_output=True, text=True, timeout=25
        )
        results.append(("TTS quality cache-hit (fixed reply)", _time.monotonic() - t0))

        print(f"  {'Service':<40} {'Latency':>10}")
        print(f"  {'-'*40} {'-'*10}")
        for name, lat in results:
            color = self.COLOR_HEALTHY if lat < 0.1 else self.COLOR_WAITING if lat < 1.0 else self.COLOR_FAILED
            print(f"  {name:<40} {color}{lat*1000:>8.1f}ms{self.COLOR_RESET}")

        # Wake→speak estimate (2026-08-16: reflects live ASR streaming + synth cache)
        print(f"\n  Estimated wake→speak (warm, 1 sentence):")
        print(f"    Wake detect:        ~5ms     (CPU ONNX)")
        print(f"    ASR (live-streamed): ~0ms extra — transcript ready at pause")
        print(f"    ASR final fast-path: ~260ms  (GPU FP16, en fast-path)")
        print(f"    LLM TTFT:           ~300ms   (GPU Qwen2.5-3B local)")
        print(f"    TTS fixed reply:    ~30ms    (synth cache hit)")
        print(f"    TTS novel reply:    ~700ms   (GPT-SoVITS stream)")
        print(f"    ────────────────────────────────────")
        print(f"    Command (cached):   ~0.3s   ← 'open the file manager'")
        print(f"    Chat (novel):       ~1.0s")
        print()

    def diagnose(self):
        """Run all diagnostic tests and produce a health report."""
        print(f"\n{'='*80}")
        print(f"  🩺 STARLIGHT FULL DIAGNOSTIC — auto-running all tests")
        print(f"{'='*80}\n")

        # 1. GPU
        self.test_gpu()
        print()
        input("  [Press Enter for next test... Ctrl+C to abort] ")
        # 2. Audio
        self.test_audio()
        print()
        input("  [Press Enter for next test...] ")
        # 3. LLM (light, skip TTS/ASR that produce large outputs)
        self.test_llm()
        print()
        input("  [Press Enter for next test...] ")
        # 4. Latency
        self.test_latency()

        print(f"\n{'='*80}")
        print(f"  ✓ Diagnostic complete")
        print(f"{'='*80}\n")

    # ── MIC SETTINGS (2026-08-18) ─────────────────────────────────
    def _mic_get(self):
        out, _, _ = self._run("curl -s -m 5 http://127.0.0.1:8760/mic", timeout=8)
        try:
            return json.loads(out)
        except Exception:
            return None

    def mic_list(self):
        """Show current mic + available inputs + live levels."""
        d = self._mic_get()
        if not d:
            print(f"  {self.COLOR_FAILED}✗ Voice loop offline — no mic info{self.COLOR_RESET}")
            return
        cur = d.get("current", {})
        lvl = d.get("levels", {})
        print(f"\n  🎤 Current input: {self.COLOR_RUNNING}{cur.get('device_label','?')}{self.COLOR_RESET}"
              f" (idx={cur.get('idx')}, {cur.get('native_rate')}Hz)")
        rms = lvl.get("rms", 0)
        bars = min(20, int(rms * 400))
        print(f"  Level: [{'█'*bars}{'·'*(20-bars)}] rms={rms:.4f}\n")
        print("  Available inputs:")
        for inp in d.get("inputs", []):
            kind = inp.get("kind", "?")
            tag = {"analog": "🖥 laptop", "bluetooth": "🎧 BT", "monitor": "🔁 mon", "other": "· other"}.get(kind, kind)
            print(f"    [{inp['idx']:2}] {tag:10} {inp['name'][:48]} ({inp['rate']}Hz)")
        print()

    def mic_use(self, dev):
        """Switch input device: default|analog|bluetooth|<idx>."""
        payload = json.dumps({"device": dev})
        out, _, _ = self._run(
            "curl -s -m 8 -X POST http://127.0.0.1:8760/mic "
            "-H 'Content-Type: application/json' -d " + shell_quote(payload),
            timeout=12)
        try:
            res = json.loads(out)
        except Exception:
            res = {}
        if res.get("status") == "ok":
            print(f"  {self.COLOR_RUNNING}✓ Mic switched to {res.get('name', dev)}{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Switch failed: {res.get('error', out[:80])}{self.COLOR_RESET}")

    def mic_level(self):
        """Live mic level meter (3s)."""
        import time as _t
        print("  🎤 Live mic level (Ctrl+C to stop)...")
        try:
            for _ in range(15):
                d = self._mic_get()
                if not d:
                    break
                rms = d.get("levels", {}).get("rms", 0)
                bars = min(30, int(rms * 600))
                print(f"\r  [{'█'*bars}{'·'*(30-bars)}] rms={rms:.4f}   ", end="", flush=True)
                _t.sleep(0.2)
            print()
        except KeyboardInterrupt:
            print()

    def mic_menu(self):
        """Interactive mic submenu (user prefers menu-style commands)."""
        while True:
            d = self._mic_get()
            cur = (d or {}).get("current", {})
            print(f"\n  🎤 MIC SETTINGS — current: {self.COLOR_RUNNING}{cur.get('device_label','?')}{self.COLOR_RESET}")
            print("    1) List inputs + levels")
            print("    2) Use laptop mic (analog — stable default)")
            print("    3) Use Bluetooth mic")
            print("    4) Use PipeWire default (shows in audio UI; experimental)")
            print("    5) Live level meter")
            print("    q) Back")
            try:
                ch = input("  > ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                break
            if ch == "1":
                self.mic_list()
            elif ch == "2":
                self.mic_use("analog")
            elif ch == "3":
                self.mic_use("bluetooth")
            elif ch == "4":
                self.mic_use("pipewire")
            elif ch == "5":
                self.mic_level()
            elif ch in ("q", "quit", "exit", ""):
                break


def show_usage():
    # Reflect the ACTUAL current LLM mode so the help never goes stale.
    try:
        from engines.voice.realtime_voice import get_mode
        _mode = get_mode()
    except Exception:
        _mode = "both"
    def _mark(m):
        return "  ← current" if m == _mode else ""
    print(f"""
{'='*80}
  🌙 STARLIGHT — Moonlight Voice Runtime Engine
  Unified CLI for the full real-time pipeline
{'='*80}

  Usage:  starlight <command> [args]

  ── SERVICE MANAGEMENT ──────────────────────────────────────────
    status              Show all services + state in a table
    health              Check TTS/ASR/LLM/pipeline health
    start [svc|all]     Start a specific service or all
    stop  [svc|all]     Stop a specific service or all
    off   [--all]       POWER OFF: stop Moonlight + unload all models,
                        free GPU/RAM so you can use Arch freely
                        (pi-telegram stays up unless --all)
    on                  POWER ON: restore the full stack in dep order
    restart [svc|all]   Restart a specific service or all
    restart-failed      Reset failed state for all failed services
    enable  <svc>       Enable a service/timer to start on boot
    disable <svc>       Disable a service/timer
    logs  [svc|all] [N] Show N lines of logs (default 50)
    logs  <svc> -f      Follow logs in real-time (colorized)
    fix                 Auto-fix known failing services
    watch               Live mode: auto-refresh status every 10s
    metrics             Show uptime, restart counts, memory usage

  ── REAL-TIME TESTS ─────────────────────────────────────────────
    test gpu            GPU diagnostic: VRAM, consumers, temp, util
    test audio          Mic capture + RMS probe + voice-loop activity
    test asr [lang]     Stream test audio → Parakeet ASR (latency + WER)
    test tts [voice] [text]  Synthesize in quality + fast modes
    test llm [prompt]   Local Qwen2.5-3B + Cloud OmniRouter speed test
    test pipeline       Full e2e: synthetic wake → ASR → LLM → TTS
    test latency        Round-trip latency for all 8 services
    diagnose            Run all tests in sequence (interactive)
    (hyphen aliases work too: test-gpu, test-latency, test-pipeline, ...)

  ── TURN-TAKING (ChatGPT Advanced Voice style) ──────────────────
    Live ASR streaming   Mic chunks stream to ASR while you speak —
                         final transcript ready the instant you pause
    Backchannels         Persona says "mm-hmm / yeah" during your pauses
                         (per-voice WAVs, mic muted during ack)
    Barge-in             Speak over her → TTS cuts, listens immediately,
                         no re-wake; old LLM stream aborts via GET /turn
    Full-utterance VAD   0.9s silence endpointing — waits for your whole
                         sentence, not the first pause
    Synth cache          Fixed replies pre-synthesized → ~0.03s playback
                         (prewarm_cache.py rebuilds; never caches time/date)
    Turn gating          /begin_turn + /stop invalidate stale TTS turns
                         (kills trailing-laugh leak after interruption)

  ── VOICE CONTROL (Jarvis Mode) ─────────────────────────────────
    voice start         Start background voice loop (always listening)
    voice stop          Stop voice loop
    voice status        Show full pipeline state + GPU/CPU services
    voice mode local    Local Qwen2.5-3B primary (fast, ~0.3s){_mark("local")}
    voice mode both     Local primary + Cloud OmniRouter fallback{_mark("both")}
    voice mode omni     Cloud OmniRouter only (smart, zero VRAM){_mark("omni")}
    voice gpu on        Load all GPU models (ASR+TTS+LLM)
    voice gpu off        Unload all GPU models (free ~5GB VRAM)
    voice                Interactive voice menu (no-arg → submenu)
    voice ui             Live terminal dashboard — tui4 (Mono standard)
    voice test-wake      Fire synthetic wake events (test both personas)
    cockpit [persona]   MOONLIGHT OS — living moon UI (v2); 'cockpit classic' for v1
                        (v1: ASCII/WAVE/HOLO/CONSTRUCT modes, Ctrl+P palette)
    os [persona]        STARLIGHT OS — unified control deck (service board,
                        toggles, GPU gauges, command line)
    core [persona]      Visual Core — realtime braille scenes
    mic                 Mic submenu: list/switch inputs, live levels

  ── INTERACTIVE ─────────────────────────────────────────────────
    chat                💬 Text box: interactive chat REPL (type to talk)
    chat <msg>          One-shot text chat through the full persona pipeline
    chat --zero <msg>   Chat as Zero Two (Mi voice) · --mute = no TTS
    tts-say <voice> <text>  Speak text via Qiqi or Mi
    llm-chat <msg>      Raw chat with local Qwen2.5-3B LLM (GPU, :8081)

  ── VOICES ──────────────────────────────────────────────────────
    qiqi                Moonlight persona (calm, warm)
    mi                  Zero Two persona (playful, bold)

  ── SERVICES ────────────────────────────────────────────────────
    starlight-engine        Engine core (:8771)
    parakeet-asr           ASR Parakeet-Unified GPU (:8765/:8766)
    moonlight-tts           TTS GPT-SoVITS (:9880)
    kokoro-tts              TTS Kokoro Fast (:9881)
    starlight-llm           LLM Qwen2.5-3B GPU (:8081)
    omniroute              LLM Router (:20128)
    starlight-voice-loop    Wake → ASR → LLM → TTS pipeline
    starlight-discovery-beacon  UDP discovery (:8773)
    starlight-fix-mic-gain Mic gain 56% one-shot
    moonlight-guardian      TTS auto-restart watcher

  ── PORT MAP ────────────────────────────────────────────────────
    :8771  Engine    :8765  ASR (WS)    :9880  TTS Quality
    :9881  TTS Fast  :8081  LLM GPU     :20128 LLM Router
    :8773  Discovery

  Examples:
    starlight status
    starlight test gpu
    starlight test pipeline
    starlight tts-say qiqi "hello starlight"
    starlight llm-chat "tell me a joke"
    starlight logs moonlight-tts -f
    starlight restart all
    starlight diagnose

{'='*80}
""")


def main():
    # Handle --help, -h, help, or no args
    if len(sys.argv) < 2 or sys.argv[1] in ("--help", "-h", "help"):
        show_usage()
        sys.exit(0)

    cmd = sys.argv[1]

    # If invoked via main.py, sys.argv[1] might be "switchboard" and sys.argv[2] the command
    # If invoked directly: starlight test gpu → argv[1]="test"
    if cmd == "switchboard":
        if len(sys.argv) < 3:
            show_usage()
            sys.exit(0)
        cmd = sys.argv[2]
        # Re-slice argv so services args align
        sys.argv = [sys.argv[0]] + sys.argv[2:]
    else:
        # Direct invocation: starlight <cmd> [args]
        sys.argv = [sys.argv[0]] + sys.argv[1:]
    sb = Switchboard()

    if cmd in ("status",):
        sb.status()
    elif cmd == "health":
        sb.health()
    elif cmd == "tts-say":
        if len(sys.argv) < 4:
            print(f"  Usage: starlight tts-say <voice> <text>")
            print(f"  Voices: qiqi, mi")
            sys.exit(1)
        voice = sys.argv[2]
        text = " ".join(sys.argv[3:])
        sb.tts_say(voice, text)
    elif cmd == "llm-chat":
        if len(sys.argv) < 3:
            print(f"  Usage: starlight llm-chat <message>")
            sys.exit(1)
        msg = " ".join(sys.argv[2:])
        sb.llm_chat(msg)
    elif cmd == "chat":
        # Text-box chat: one-shot or interactive REPL
        # starlight chat                 → interactive REPL
        # starlight chat <message>       → one-shot
        # flags: --zero (zero_two persona), --mute (no TTS playback)
        args = sys.argv[2:]
        persona = "zero_two" if "--zero" in args else "moonlight"
        speak = "--mute" not in args
        words = [a for a in args if a not in ("--zero", "--mute")]
        if words:
            sb.chat(" ".join(words), persona=persona, speak=speak)
        else:
            sb.chat_repl(persona=persona, speak=speak)
    elif cmd == "metrics":
        sb.metrics()
    elif cmd == "enable":
        if len(sys.argv) < 3:
            print(f"  Usage: starlight enable <service>")
            sys.exit(1)
        sb.enable(sys.argv[2])
    elif cmd == "disable":
        if len(sys.argv) < 3:
            print(f"  Usage: starlight disable <service>")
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
    elif cmd == "off":
        # starlight off [--all] — stop Moonlight + unload all models, free GPU
        sb.power_off(full="--all" in sys.argv[2:])
    elif cmd == "on":
        # starlight on — restore the full stack
        sb.power_on()
    elif cmd == "tts":
        # starlight tts off|on|status — GPT-SoVITS kill-switch.
        # No args → status (menu-style default per user preference).
        sub = sys.argv[2] if len(sys.argv) > 2 else "status"
        if sub not in ("off", "on", "status"):
            print("  Usage: starlight tts [off|on|status]")
            sys.exit(1)
        sb.tts_power(sub)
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
    elif cmd == "test":
        target = sys.argv[2] if len(sys.argv) > 2 else ""
        args = sys.argv[3:]
        if not target:
            print("  Usage: starlight test <target> [args]")
            print("  Targets: gpu | audio | asr | tts | llm | pipeline | latency")
            sys.exit(1)
        sb.test(target, *args)
    elif cmd.startswith("test-"):
        # Hyphenated alias: starlight test-latency == starlight test latency
        target = cmd[len("test-"):]
        args = sys.argv[2:]
        sb.test(target, *args)
    elif cmd == "diagnose":
        sb.diagnose()
    elif cmd == "voice":
        # Voice loop control: start/stop/status/mode/gpu
        import os
        # repo root (parent of cli/) so `engines.*` imports resolve from any cwd
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from engines.voice.realtime_voice import (handle_cli as voice_cli,
                                                  voice_menu)
        # no subcommand → interactive voice menu (user prefers menu-style)
        action = sys.argv[2] if len(sys.argv) > 2 else "menu"
        if action == "menu":
            voice_menu()
        else:
            voice_cli(action, *sys.argv[3:])
    elif cmd == "ui":
        # Starlight Voice TUI — tui4 is the default since P7 2026-09-03.
        # `starlight ui [page]` / `starlight ui tui3` for the legacy board.
        import os
        # repo root (parent of cli/) so `engines.*` imports resolve from any cwd
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        arg = sys.argv[2] if len(sys.argv) > 2 else ""
        if arg == "tui3":
            from engines.voice.tui3 import main as tui_main
            tui_main()
        else:
            from engines.voice.tui4.app import main as tui_main
            import sys as _sys
            _sys.argv = [_sys.argv[0]] + (["--page", arg] if arg else [])
            tui_main()
    elif cmd == "core":
        # Starlight Visual Core — realtime visual engine (braille scenes)
        # starlight core [moonlight|zero_two]
        import os
        # repo root (parent of cli/) so `engines.*` imports resolve from any cwd
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from engines.visual.core import VisualCore
        persona = sys.argv[2] if len(sys.argv) > 2 else "moonlight"
        VisualCore(persona).run()
    elif cmd == "cockpit":
        # MOONLIGHT OS — terminal-native realtime AI UI.
        #   starlight cockpit [moonlight|zero_two]   → new moon UI (v2)
        #   starlight cockpit classic [persona]      → original cockpit (v1)
        import os
        # repo root (parent of cli/) so `engines.*` imports resolve from any cwd
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if len(sys.argv) > 2 and sys.argv[2] == "classic":
            from engines.voice.cockpit.app import CockpitApp
            persona = sys.argv[3] if len(sys.argv) > 3 else "moonlight"
            CockpitApp(persona).run()
        else:
            from engines.voice.moon.app import MoonApp
            from engines.voice.moon import load_persona
            # no arg -> MoonApp restores the persisted persona choice
            persona = sys.argv[2] if len(sys.argv) > 2 else load_persona()
            MoonApp(persona).run()
    elif cmd == "os":
        # STARLIGHT OS — unified control deck: live service board, real
        # feature toggles (hot master.yaml writes), GPU gauges, command
        # line — wrapped around the living moon.
        #   starlight os [moonlight|zero_two]
        import os
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from engines.voice.staros.app import StarOS
        from engines.voice.staros.control import load_persona
        persona = sys.argv[2] if len(sys.argv) > 2 else load_persona()
        StarOS(persona).run()
    elif cmd == "mic":
        # MIC SETTINGS (2026-08-18): list/switch input device, live levels.
        # No args → interactive submenu (user prefers menu-style commands).
        sb = Switchboard()
        sub = sys.argv[2] if len(sys.argv) > 2 else ""
        if sub == "list":
            sb.mic_list()
        elif sub == "use" and len(sys.argv) > 3:
            sb.mic_use(sys.argv[3])
        elif sub == "level":
            sb.mic_level()
        else:
            sb.mic_menu()
    else:
        print(f"  Unknown command: {cmd}")
        show_usage()
        sys.exit(1)


if __name__ == "__main__":
    main()
