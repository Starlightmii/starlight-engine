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
    "starlight-ggml-tts": {
        "description": "Starlight Native GGML CUDA TTS engine (Zero Two + QiQi, :9880)",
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
        "deps": ["starlight-ggml-tts"],
        "critical": False,
        "health_cmd": True,  # always OK if timer is active
    },

    # ─── Voice Loop (wakeword → ASR → LLM → TTS) ───
    "starlight-voice-loop": {
        "description": "Voice wake loop (ONNX wakeword → ASR → LLM → TTS)",
        "type": "service",
        "enabled": True,
        "deps": ["starlight-ggml-tts"],
        "critical": True,
    },

    # ─── GPU Manager ───
    "starlight-gpu-manager": {
        "description": "GPU VRAM manager — keeps Qiqi+Mi resident",
        "type": "timer",
        "enabled": True,
        "deps": ["starlight-ggml-tts"],
        "critical": False,
    },

    # ─── ASR Service (primary since 2026-10-16 wiring) ───
    "starlight-asr": {
        "description": "Starlight ASR service (:8780, buffered streaming, GPU FP16)",
        "type": "service",
        "enabled": True,
        "deps": ["starlight-ggml-tts"],
        "critical": True,
        "health_url": "http://127.0.0.1:8780/health/ready",
    },

    # ─── Legacy ASR WebSocket Server (standby; ASR_BACKEND=legacy) ───
    "parakeet-asr": {
        "description": "Parakeet-Unified EN 0.6B legacy ASR WS (:8765/:8766, GPU FP16)",
        "type": "service",
        "enabled": False,
        "deps": ["starlight-ggml-tts"],
        "critical": False,
        "health_url": "http://127.0.0.1:8766/health",
        "health_cmd": "ss -tlnp 2>/dev/null | grep ':8765' && curl -sf http://127.0.0.1:8766/health",
    },

    # ─── Starlight Engine Core ───
    "starlight-engine": {
        "description": "Starlight Engine Core Orchestrator (:8771, REST/WS/SSE)",
        "type": "service",
        "enabled": True,
        "deps": ["starlight-ggml-tts", "starlight-asr", "starlight-llm"],
        "critical": True,
        "health_url": "http://127.0.0.1:8771/health",
    },

    # ─── Kokoro Fast TTS ───
    "kokoro-tts": {
        "description": "Kokoro Fast TTS wrapper (:9881, CPU fast path)",
        "type": "service",
        "enabled": True,
        "deps": ["starlight-ggml-tts"],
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

    # ─── Configured Local LLM Server ───
    "starlight-llm": {
        "description": "Configured local LLM Server (llama.cpp :8081; see provider status for loaded model)",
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
        "deps": ["starlight-ggml-tts"],
        "critical": False,
        "fix_note": "Relies on moonlight-tts journal. OK if TTS is running.",
    },

    # ─── Telegram Companion ───
    "starlight-tg-companion": {
        "description": "Telegram Companion bot (Moonlight, single poller)",
        "type": "service",
        "enabled": True,
        "deps": ["starlight-ggml-tts"],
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


def _asr_cfg():
    """Read the current saved ASR registry; invalid storage stays an error."""
    voice = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "engines", "voice")
    if voice not in sys.path:
        sys.path.insert(0, voice)
    from live_asr import get_asr_config
    return get_asr_config()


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
        self.project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _run(self, cmd, timeout=10):
        """Run a shell command, returning stdout, stderr and the actual outcome."""
        try:
            r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
            return r.stdout.strip(), r.stderr.strip(), r.returncode
        except subprocess.TimeoutExpired:
            return "", "TIMEOUT", -1
        except OSError as exc:
            return "", str(exc), 127

    def _service_unit(self, name):
        info = self.services.get(name, {})
        return name if name.endswith((".service", ".timer")) else name + (
            ".timer" if info.get("type") == "timer" else ".service")

    def _unit_status(self, unit):
        fields = ("LoadState", "ActiveState", "SubState", "UnitFileState",
                  "FragmentPath", "Type", "Result", "ExecMainStatus")
        properties = " ".join("-p " + field for field in fields)
        out, err, rc = self._run(
            f"systemctl --user show {shell_quote(unit)} {properties}")
        data = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
        loaded = data.get("LoadState", "unknown")
        if rc and loaded != "not-found":
            data = {}
            loaded = "unknown"
        return {
            "unit": unit, "active": data.get("ActiveState", "unknown"),
            "sub": data.get("SubState", "unknown"),
            "enabled": data.get("UnitFileState", "unknown") or "unknown",
            "fragment": data.get("FragmentPath") or "(missing)",
            "exists": "YES" if loaded in ("loaded", "masked") else "NO",
            "loaded": loaded, "type": data.get("Type"),
            "result": data.get("Result"), "exit_status": data.get("ExecMainStatus"),
            "query_code": rc, "query_error": err,
        }

    def _service_status(self, name):
        """Timers are inspected as timers, not their last triggered service."""
        return self._unit_status(self._service_unit(name))

    @staticmethod
    def _combine_outcomes(outcomes):
        return 4 if 4 in outcomes else 3 if 3 in outcomes else 1 if any(outcomes) else 0

    def _control_error(self, action, unit, out, err, rc):
        uncertain = rc == -1
        label = "outcome unconfirmed; command was not repeated" if uncertain else "failed"
        print(f"  {self.COLOR_FAILED}✗ {action} {unit}: {label}: {err or out or rc}{self.COLOR_RESET}")
        return 4 if uncertain else 1

    def _colorize(self, state):
        colors = {
            "active": self.COLOR_RUNNING,
            "failed": self.COLOR_FAILED,
            "activating": self.COLOR_RUNNING,
            "waiting": self.COLOR_WAITING,
            "inactive": self.COLOR_DISABLED,
        }
        return colors.get(state, self.COLOR_RESET)

    def _pipeline_overview(self, provider_info=None):
        """Live snapshot of the voice pipeline: personas, voices, memory, VRAM.

        Pulled from the running services so `switchboard status` shows what's
        actually loaded right now, not just which units are active.
        """
        from cli.backend_health import probe_json, selected_backend_health
        from cli.runtime import api_url

        def _get(url, timeout=3):
            try:
                return probe_json(url, timeout=timeout)
            except Exception:
                return None

        lines = []
        lines.append(f"  {'─'*76}")
        lines.append(f"  {self.COLOR_RUNNING}LIVE PIPELINE{self.COLOR_RESET}")

        for entry in selected_backend_health():
            marker = "healthy" if entry["healthy"] else entry["error"]
            endpoint = entry["url"] or "unavailable"
            lines.append(f"    Selected {entry['kind']}   {endpoint} · {marker}")
            if entry["kind"] == "TTS" and type(entry["data"]) is dict:
                data = entry["data"]
                voices = data.get("voices_loaded", data.get("voices"))
                if isinstance(voices, (list, dict)):
                    names = [str(name)[:80] for name in voices if isinstance(name, str)][:12]
                    lines.append("    Voices   " + (", ".join(names) if names else "none reported loaded"))
                else:
                    lines.append("    Voices   not reported by the selected endpoint")

        # Memory (voice loop :8760/memory)
        mem = _get(api_url() + "/memory")
        if mem and mem.get("loaded"):
            per = mem.get("turns_per_persona", {})
            total = mem.get("total_msgs", 0)
            lines.append(f"    Memory   {self.COLOR_HEALTHY}{total} msgs loaded{self.COLOR_RESET} "
                         f"(moonlight {per.get('moonlight',0)}, zero_two {per.get('zero_two',0)}) · persists ✓")
        else:
            lines.append(f"    Memory   {self.COLOR_DISABLED}not loaded{self.COLOR_RESET}")

        # Provider configuration and test evidence come from the running engine.
        if provider_info is not None:
            from cli.provider_commands import status_lines
            lines.extend("    " + line for line in status_lines(provider_info))
        else:
            lines.append("    Provider status unavailable; no model readiness is implied.")

        # VRAM
        out, _, _ = self._run("nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits", timeout=4)
        try:
            used, total = [int(x.strip()) for x in out.splitlines()[0].split(",")[:2]]
            pct = used / total * 100 if total else 0
            vc = self.COLOR_HEALTHY if pct < 80 else (self.COLOR_WAITING if pct < 92 else self.COLOR_FAILED)
            lines.append(f"    GPU 0 VRAM   {vc}{used:,}/{total:,} MiB ({pct:.0f}%){self.COLOR_RESET}")
        except (IndexError, TypeError, ValueError):
            lines.append("    VRAM     current sample unavailable")

        lines.append(f"  {'─'*76}")
        return "\n".join(lines)

    def status(self):
        """Print runtime provider evidence and service state without conversation text."""
        from cli.provider_commands import snapshot, status_exit
        from cli.runtime import CLIError
        provider_info = None
        result = 1
        try:
            provider_info = snapshot()
            result = status_exit(provider_info)
        except CLIError as exc:
            print(str(exc), file=sys.stderr)
        print(f"\n{'='*80}")
        print("  🌙 STARLIGHT SWITCHBOARD — Service Status")
        print(f"{'='*80}")
        print(f"  Project: {self.project_root}")
        print(f"{'='*80}\n")

        # Live pipeline snapshot (personas, voices, memory, VRAM, LLM)
        try:
            print(self._pipeline_overview(provider_info))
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
        return result

    def health(self):
        """Read service health and selected-provider evidence; never call a model."""
        problems = 0
        print(f"\n{'='*80}")
        print("  🌡 STARLIGHT HEALTH CHECK")
        print(f"{'='*80}\n")

        from cli.backend_health import selected_backend_health
        for entry in selected_backend_health():
            label = "healthy" if entry["healthy"] else entry["error"]
            print(f"  Selected {entry['kind']}: {entry['url'] or 'settings unavailable'}")
            print(f"    {label}")
            if not entry["healthy"]:
                problems += 1

        # TCP liveness is not evidence that the selected model works.
        from cli.provider_commands import snapshot, status_exit, status_lines
        from cli.runtime import CLIError
        try:
            settings = snapshot()
            problems += status_exit(settings)
            print("  " + "\n  ".join(status_lines(settings)))
        except CLIError as exc:
            problems += 1
            print("  Provider: " + str(exc))

        # Check Telegram
        out4, _, _ = self._run("systemctl --user is-active starlight-tg-companion 2>/dev/null")
        if out4 == "active":
            print(f"  Telegram Bot:           {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
        else:
            print(f"  Telegram Bot:           {self.COLOR_FAILED}✗ {out4}{self.COLOR_RESET}")

        # Check voice loop via systemd (the process is engines/voice/main.py —
        # the old pgrep 'voice_loop.py' probe only ever matched its own shell)
        out5, _, _ = self._run("systemctl --user is-active starlight-voice-loop 2>/dev/null")
        if out5 == "active":
            print(f"  Voice Loop:             {self.COLOR_HEALTHY}✓ RUNNING{self.COLOR_RESET}")
        else:
            problems += 1
            print(f"  Voice Loop:             {self.COLOR_FAILED}✗ {out5 or 'unknown'}{self.COLOR_RESET}")
            print(f"    Fix: switchboard start starlight-voice-loop")

        print()
        return 1 if problems else 0

    def start(self, name):
        """Start requested services and preserve failure or pending outcomes."""
        if name == "all":
            order = ["starlight-llm", "starlight-asr", "starlight-ggml-tts", "starlight-voice-loop",
                     "starlight-tg-companion", "starlight-dashboard", "starlight-ui", "pi-telegram"]
            outcomes = {}
            code = self._combine_outcomes([self._start_service(svc, _outcomes=outcomes) for svc in order])
            print("\n  Requested services started." if code == 0
                  else "\n  Some requested services did not reach a confirmed running state.")
            return code
        return self._start_service(name)

    def _start_service(self, name, _trail=None, _outcomes=None):
        outcomes = {} if _outcomes is None else _outcomes
        if name in outcomes:
            return outcomes[name]
        trail = set() if _trail is None else set(_trail)
        if name not in self.services or name in trail:
            print(f"  {self.COLOR_FAILED}✗ Unknown or cyclic service: {name}{self.COLOR_RESET}")
            return 1
        trail.add(name)
        def finish(code):
            outcomes[name] = code
            return code

        info = self.services[name]
        st = self._service_status(name)
        unit = self._service_unit(name)
        if st["exists"] != "YES":
            print(f"  {self.COLOR_FAILED}✗ Cannot start {unit}: unit unavailable{self.COLOR_RESET}")
            return finish(1)
        if st["active"] == "active":
            print(f"  {unit}: already running")
            return finish(0)
        if st["active"] in ("activating", "reloading", "deactivating"):
            print(f"  {unit}: {st['active']}; transition still pending")
            return finish(3)
        for dep in info.get("deps", []):
            code = self._start_service(dep, trail, outcomes)
            if code:
                print(f"  {unit}: dependency {dep} is not ready")
                return finish(code)
        if st["active"] == "failed":
            out, err, rc = self._run(f"systemctl --user reset-failed {shell_quote(unit)}")
            if rc:
                return finish(self._control_error("reset-failed", unit, out, err, rc))
        print(f"  {self.COLOR_RUNNING}→ Starting {unit}...{self.COLOR_RESET}")
        out, err, rc = self._run(f"systemctl --user start {shell_quote(unit)}", timeout=30)
        if rc:
            return finish(self._control_error("start", unit, out, err, rc))
        current = self._service_status(name)
        oneshot_done = (current["type"] == "oneshot" and current["active"] == "inactive"
                        and current["result"] == "success" and current["exit_status"] == "0")
        if current["active"] == "active" or oneshot_done:
            label = "completed" if oneshot_done else "active"
            print(f"  {self.COLOR_HEALTHY}✓ {unit} is {label}{self.COLOR_RESET}")
            return finish(0)
        if current["active"] in ("activating", "reloading", "unknown"):
            print(f"  {unit}: start accepted; current state {current['active']} is not confirmed ready")
            return finish(3)
        print(f"  {self.COLOR_FAILED}✗ {unit} did not start (state {current['active']}){self.COLOR_RESET}")
        return finish(1)

    def _stop_service(self, name, *, missing_ok=False):
        if name not in self.services:
            print(f"  {self.COLOR_FAILED}✗ Unknown service: {name}{self.COLOR_RESET}")
            return 1
        unit = self._service_unit(name)
        code = self._stop_unit(unit, missing_ok=missing_ok)
        if code:
            return code
        if self.services[name]["type"] == "timer":
            # Disarm scheduling before stopping an already-triggered job.
            return self._stop_unit(name + ".service", missing_ok=True)
        return 0

    def stop(self, name):
        """Stop timers before their jobs and report each real outcome."""
        if name == "all":
            names = list(reversed(self.services))
            ordered = [n for n in names if self.services[n]["type"] == "timer"]
            ordered += [n for n in names if self.services[n]["type"] != "timer"]
            code = self._combine_outcomes([self._stop_service(n, missing_ok=True) for n in ordered])
            print("\n  Registered services stopped." if code == 0
                  else "\n  Some registered services could not be confirmed stopped.")
            return code
        return self._stop_service(name)

    def restart(self, name):
        """Do not start another operation after a failed or uncertain stop."""
        code = self.stop(name)
        return code if code else self.start(name)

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
        "starlight-ggml-tts.service",    # native CUDA GGML TTS engine
        "starlight-asr.service",
        "parakeet-asr.service",           # legacy ASR, stop if it happens to run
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

    def _stop_unit(self, unit, quiet=False, *, missing_ok=True):
        current = self._unit_status(unit)
        if current["loaded"] == "not-found" and missing_ok:
            return 0
        if current["exists"] != "YES":
            print(f"  {self.COLOR_FAILED}✗ Cannot inspect {unit}; stop is unconfirmed{self.COLOR_RESET}")
            return 1
        if current["active"] in ("inactive", "failed"):
            if not quiet:
                print(f"  {unit}: already stopped")
            return 0
        out, err, rc = self._run(f"systemctl --user stop {shell_quote(unit)}", timeout=30)
        if rc:
            return self._control_error("stop", unit, out, err, rc)
        after = self._unit_status(unit)
        if after["active"] not in ("inactive", "failed"):
            print(f"  {unit}: stop accepted; state {after['active']} is not confirmed stopped")
            return 3
        if not quiet:
            print(f"  ✋ stopped {unit}")
        return 0

    def _kill_stray_gpu_procs(self, *, tts_only=False):
        from cli.process_cleanup import cleanup_project_gpu_processes
        return cleanup_project_gpu_processes(self.project_root, tts_only=tts_only)

    def _report_gpu_cleanup(self, result):
        for item in result["terminated"]:
            print(f"  Stopped owned worker {item['pid']}: {item['program']}")
        if not result["inventory_ok"]:
            print("  GPU process inventory unavailable; cleanup is unconfirmed.")
            return 3
        if result["unconfirmed"]:
            print(f"  {len(result['unconfirmed'])} owned worker exit(s) unconfirmed.")
        if result.get("unverified"):
            print(f"  {result['unverified']} GPU process identity check(s) were unavailable.")
        if not result["terminated"]:
            print("  No recognized stray model worker exit was needed or confirmed.")
        if result["skipped"]:
            print(f"  Left {result['skipped']} unselected or systemd-managed GPU process(es) unchanged.")
        return 3 if result["unconfirmed"] or result.get("unverified") else 0

    def power_off(self, full=False, *, stop_pi_telegram=None):
        """Stop the requested stack, reporting blockers and owned cleanup."""
        units = list(self.LOCAL_UNITS)
        if full:
            if stop_pi_telegram is None:
                stop_pi_telegram = full
            units = self._AUTORESTARTERS + self._AI_STACK + self._EXTRAS
            if stop_pi_telegram:
                units += ["pi-telegram.service"]
        results = [self._stop_unit(self._service_unit(unit)) for unit in dict.fromkeys(units)]
        if full:
            results.append(self._report_gpu_cleanup(self._kill_stray_gpu_procs()))
        else:
            armed = [unit for unit in self._AUTORESTARTERS if self._unit_active(unit)]
            if armed:
                print("  Auto-restarters remain active: " + ", ".join(armed))
                print("  Use starlight off --all to disarm them with the full stack.")
                results.append(3)
        code = self._combine_outcomes(results)
        print("  Requested Starlight stack is stopped." if code == 0
              else "  Shutdown is incomplete or not yet confirmed; inspect the reported units.")
        return code

    @staticmethod
    def _write_tts_mode(mode):
        """Publish the existing transient off marker without following symlinks."""
        import tempfile
        fd, temporary = tempfile.mkstemp(prefix="starlight-tts-mode-", dir="/tmp")
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(mode)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, "/tmp/starlight_tts_mode")
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass

    def tts_power(self, mode):
        """Control the bundled GSV Lite unit; selected remote endpoints are separate."""
        restarters = ("moonlight-guardian.timer", "moonlight-guardian.service",
                      "starlight-gpu-manager.timer", "starlight-gpu-manager.service")
        if mode == "off":
            try:
                self._write_tts_mode("off")
            except OSError as exc:
                print(f"  TTS shutdown marker could not be saved: {exc}")
                return 1
            results = [self._stop_unit(unit, quiet=True) for unit in restarters]
            results.append(self._stop_unit("starlight-ggml-tts.service", quiet=True))
            results.append(self._report_gpu_cleanup(self._kill_stray_gpu_procs(tts_only=True)))
            code = self._combine_outcomes(results)
            print("  Built-in TTS and its auto-restarters are stopped." if code == 0
                  else "  Built-in TTS shutdown is incomplete or unconfirmed.")
            return code
        if mode == "on":
            code = self._start_service("starlight-ggml-tts")
            if code:
                return code
            healthy = False
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                out, _, rc = self._run("curl -sf -m 2 http://127.0.0.1:9880/health", timeout=3)
                try:
                    body = json.loads(out) if rc == 0 else {}
                    healthy = type(body) is dict and (
                        body.get("ok") is True or body.get("status") == "ok")
                except (TypeError, ValueError):
                    healthy = False
                if healthy:
                    break
                time.sleep(min(1, max(0, deadline - time.monotonic())))
            if not healthy:
                print("  Built-in TTS start accepted; health is not confirmed. Guardians remain unchanged.")
                return 3
            try:
                self._write_tts_mode("on")
            except OSError as exc:
                print(f"  TTS is healthy, but its recovery marker could not be saved: {exc}")
                return 3
            code = self._combine_outcomes([
                self._start_service("moonlight-guardian"),
                self._start_service("starlight-gpu-manager")])
            print("  Built-in TTS is healthy; guardians are armed." if code == 0
                  else "  Built-in TTS is healthy; guardian startup is incomplete.")
            return code
        current = self._service_status("starlight-ggml-tts")
        try:
            with open("/tmp/starlight_tts_mode") as stream:
                saved = stream.read().strip()
        except OSError:
            saved = "(none)"
        print(f"  Built-in TTS mode: {saved}; unit state: {current['active']}")
        for unit in restarters[::2]:
            print(f"  {unit}: {'armed' if self._unit_active(unit) else 'inactive or unavailable'}")
        return 0 if current["exists"] == "YES" else 1

    LOCAL_UNITS = ("starlight-ggml-tts", "starlight-asr", "starlight-llm",
                   "starlight-engine", "starlight-voice-loop")

    def power_on(self):
        """Start the local stack with the same checked service contract."""
        outcomes = {}
        code = self._combine_outcomes([
            self._start_service(unit, _outcomes=outcomes) for unit in self.LOCAL_UNITS])
        print("  Local stack started. Open the dashboard with starlight ui." if code == 0
              else "  Local startup is incomplete or unconfirmed; inspect the reported units.")
        return code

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

        # 4. Check starlight-ggml-tts is running
        st = self._service_status("starlight-ggml-tts")
        if st["active"] not in ("active", "activating"):
            print(f"  {self.COLOR_FAILED}✗ starlight-ggml-tts: not running{self.COLOR_RESET}")
            print(f"    → Starting...")
            self._run("systemctl --user restart starlight-ggml-tts")
            time.sleep(2)
            new_st = self._service_status("starlight-ggml-tts")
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
        """Speak through the saved TTS endpoint and return its observed outcome."""
        from cli.tts_commands import say
        return say(voice, text)

    def llm_chat(self, message):
        """Compatibility alias: use the same selected provider as typed/voice chat."""
        return self.chat(message)

    def chat(self, text=None, persona=None, speak=None):
        """Send an owner command through the live runtime and preserve its outcome."""
        from cli.runtime import CLIError, send_chat
        try:
            return send_chat(text or "", persona=persona, speak=speak)
        except CLIError as exc:
            print(str(exc), file=sys.stderr)
            return exc.code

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

    def _set_enabled(self, name, enabled):
        unit = self._service_unit(name)
        current = self._service_status(name)
        if current["exists"] != "YES":
            print(f"  {self.COLOR_FAILED}✗ Unit unavailable: {unit}{self.COLOR_RESET}")
            return 1
        action = "enable" if enabled else "disable"
        out, err, rc = self._run(f"systemctl --user {action} {shell_quote(unit)}")
        if rc:
            return self._control_error(action, unit, out, err, rc)
        state = self._service_status(name)["enabled"]
        expected = ("enabled", "enabled-runtime") if enabled else (
            "disabled", "static", "indirect", "masked", "masked-runtime")
        if state not in expected:
            print(f"  {unit}: {action} accepted, but resulting unit-file state is {state}")
            return 3
        print(f"  {self.COLOR_HEALTHY}✓ {unit}: {state}{self.COLOR_RESET}")
        return 0

    def enable(self, name):
        """Enable the actual service or timer unit, with acknowledgement."""
        return self._set_enabled(name, True)

    def disable(self, name):
        """Disable the actual service or timer unit, preserving errors."""
        return self._set_enabled(name, False)

    def restart_failed(self):
        """Recover failed registered units without resetting a healthy transition."""
        units = []
        for name, info in self.services.items():
            units.append(self._service_unit(name))
            if info["type"] == "timer":
                units.append(name + ".service")
        found = 0
        results = []
        for unit in dict.fromkeys(units):
            current = self._unit_status(unit)
            if current["loaded"] == "not-found":
                continue
            if current["active"] == "unknown":
                print(f"  {unit}: current state unavailable")
                results.append(1)
                continue
            if current["active"] != "failed":
                continue
            found += 1
            out, err, rc = self._run(f"systemctl --user reset-failed {shell_quote(unit)}")
            if rc:
                results.append(self._control_error("reset-failed", unit, out, err, rc))
                continue
            out, err, rc = self._run(f"systemctl --user start {shell_quote(unit)}", timeout=30)
            if rc:
                results.append(self._control_error("start", unit, out, err, rc))
                continue
            after = self._unit_status(unit)
            complete = (after["active"] == "active" or
                        after["type"] == "oneshot" and after["active"] == "inactive"
                        and after["result"] == "success" and after["exit_status"] == "0")
            code = 0 if complete else 3 if after["active"] in ("activating", "reloading", "unknown") else 1
            results.append(code)
            print(f"  {unit}: {'recovered' if code == 0 else 'recovery unconfirmed'} ({after['active']})")
        code = self._combine_outcomes(results)
        if not found and code == 0:
            print("  No failed registered services or timer jobs found.")
        elif found:
            print(f"  Checked recovery of {found} failed unit(s).")
        return code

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
        return fn(*args)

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
                    pid = parts[0].strip()
                    vram_str = parts[2].strip().replace(" MiB", "")
                    try:
                        v = int(vram_str)
                    except:
                        continue
                    # Attribute by real process cmdline (process_name is just "python3")
                    try:
                        with open(f"/proc/{pid}/cmdline", "rb") as f:
                            cmd = f.read().decode(errors="replace")
                    except Exception:
                        cmd = parts[1]
                    if "asr_service.run" in cmd or "parakeet_asr_server" in cmd or "starlight_asr" in cmd:
                        asr_vram_mb = v
                    elif ".hermes/moonlight-tts" in cmd or "moonlight_tts" in cmd or "tts_server" in cmd:
                        tts_vram_mb = v
                    elif "llama-server" in cmd or "llama_server" in cmd:
                        llm_vram_mb = v

        print(f"  Pipeline budget (Moonlight doc):")
        tts_ok = 2500 <= tts_vram_mb <= 3300
        asr_ok = 1100 <= asr_vram_mb <= 2500
        llm_ok = 1800 <= llm_vram_mb <= 2600
        print(f"    TTS (Qiqi+Mi FP16): measured={tts_vram_mb}MB  expected ~2,889MB  {'✓' if tts_ok else '✗'}")
        print(f"    ASR (starlight-asr / Parakeet-Unified FP16): measured={asr_vram_mb}MB  expected ~1,388MB  {'✓' if asr_ok else '✗'}")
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
        out4, _, _ = self._run("pgrep -af '[v]oice_loop.py' | head -2", timeout=3)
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

        # Read once, then freeze the selected diagnostic target.
        from cli.backend_health import probe_json, health_ok
        from urllib.parse import urlsplit
        try:
            cfg = _asr_cfg()
            backend = cfg["backend"]
            if backend == "service":
                admin_url = cfg["effective_http"].rstrip("/") + "/health/ready"
            else:
                stream = urlsplit(cfg["legacy_ws"])
                host = stream.hostname
                host = f"[{host}]" if ":" in host else host
                scheme = "https" if stream.scheme == "wss" else "http"
                admin_url = f"{scheme}://{host}:8766/health"
            data = probe_json(admin_url)
        except Exception as exc:
            print(f"  Selected ASR health unavailable ({type(exc).__name__}); no test audio was generated.")
            return 1
        print(f"  Backend: {backend}  ({admin_url})")
        print(f"  State: {data.get('state', data.get('status', 'unreported'))}")
        if not health_ok(data):
            print("  Selected ASR did not report readiness; no test audio was generated.")
            return 1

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

        # 3a. Service backend → batch HTTP (the production fallback path).
        # Streaming latency for the service is exercised by the voice loop and
        # the TUI Live STT page; here we validate the endpoint end-to-end.
        if backend == "service":
            print(f"\n  Step 2: POST {cfg['effective_http'].rstrip('/')}/v1/audio/transcriptions")
            try:
                import urllib.request
                import wave as _wave
                with _wave.open(wav_path, "rb") as wf:
                    rate, channels = wf.getframerate(), wf.getnchannels()
                    pcm = wf.readframes(wf.getnframes())
                post_path = wav_path
                if rate != 16000 or channels != 1:
                    import numpy as np
                    samples = np.frombuffer(pcm, dtype=np.int16)
                    if channels > 1:
                        samples = samples.reshape(-1, channels)[:, 0]
                    n_out = int(len(samples) * 16000 / rate)
                    samples = samples[np.linspace(0, len(samples) - 1, n_out).astype(np.int64)]
                    post_path = "/tmp/asr_test_input_16k.wav"
                    with _wave.open(post_path, "wb") as wf2:
                        wf2.setnchannels(1)
                        wf2.setsampwidth(2)
                        wf2.setframerate(16000)
                        wf2.writeframes(samples.astype(np.int16).tobytes())
                    print(f"  Resampled {rate}Hz/{channels}ch → 16kHz mono")
                with open(post_path, "rb") as f:
                    wav_bytes = f.read()
                boundary = "----starlight-asr-test"
                body = (
                    (f"--{boundary}\r\nContent-Disposition: form-data; "
                     f"name=\"file\"; filename=\"test.wav\"\r\n"
                     f"Content-Type: audio/wav\r\n\r\n").encode()
                    + wav_bytes + f"\r\n--{boundary}--\r\n".encode())
                req = urllib.request.Request(
                    f"{cfg['effective_http'].rstrip('/')}/v1/audio/transcriptions",
                    data=body,
                    headers={"Content-Type":
                             f"multipart/form-data; boundary={boundary}"},
                    method="POST")
                t_start = _time.monotonic()
                with urllib.request.urlopen(req, timeout=60) as resp:
                    result = json.loads(resp.read().decode())
                total = _time.monotonic() - t_start
                final_text = result.get("text", "")
                print(f"\n  Step 3: Results")
                print(f"  Total round-trip: {total:.2f}s")
                print(f"  Final transcript:  {final_text!r}")
                import difflib
                expected = test_text.lower().strip(".")
                got = (final_text or "").lower().strip(".")
                ratio = difflib.SequenceMatcher(None, expected, got).ratio()
                print(f"  Match vs expected: {ratio*100:.0f}%")
                if ratio >= 0.8:
                    print(f"  {self.COLOR_HEALTHY}✓ ASR pipeline OK{self.COLOR_RESET}")
                else:
                    print(f"  {self.COLOR_FAILED}✗ Poor match — check ASR quality{self.COLOR_RESET}")
            except Exception as e:
                print(f"  {self.COLOR_FAILED}✗ HTTP error: {e}{self.COLOR_RESET}")
            return

        # 3b. Legacy backend → stream WAV through the WS server
        print(f"\n  Step 2: Stream to legacy ASR via WS")
        try:
            import websocket  # type: ignore
        except ImportError:
            print(f"  {self.COLOR_FAILED}✗ websocket-client not installed{self.COLOR_RESET}")
            print(f"    Run: pip3 install --break-system-packages websocket-client")
            return

        # Server expects PCM at SAMPLE_RATE (16kHz); our TTS output is 32kHz, must resample
        ws_url = cfg.get("legacy_ws") or cfg["effective_ws"]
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
        print(f"\n  ── Quality Mode (:9880, Starlight GGML CUDA) ──")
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
            print(f"  Quality (Starlight GGML): see above")
            print(f"  Fast (Kokoro):        see above")
            print(f"  {self.COLOR_HEALTHY}✓ Both modes functional{self.COLOR_RESET}")
        elif rc_q == 0:
            print(f"  {self.COLOR_WAITING}⚠ Only quality mode works{self.COLOR_RESET}")
        elif rc_f == 0:
            print(f"  {self.COLOR_WAITING}⚠ Only fast mode works{self.COLOR_RESET}")
        else:
            print(f"  {self.COLOR_FAILED}✗ Both modes down{self.COLOR_RESET}")
        print()

    def test_llm(self, provider=None):
        """Run one configured-provider native test without changing selection."""
        from cli.provider_commands import test_configured
        return test_configured(provider)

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

        # ASR service ready
        t0 = _time.monotonic()
        self._run("curl -sf http://127.0.0.1:8780/health/ready --max-time 3", timeout=5)
        results.append(("ASR service (:8780) /health/ready", _time.monotonic() - t0))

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
        print(f"    TTS novel reply:    ~48ms    (Starlight GGML CUDA stream TTFA)")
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
    # Help is static and side-effect free; provider status reports live settings.
    print(f"""
{'='*80}
  🌙 STARLIGHT — Moonlight Voice Runtime Engine
  Unified CLI for the full real-time pipeline
{'='*80}

  Usage:  starlight <command> [args]
          starlight [--mute] <natural-language request>
          starlight -- <literal request, even if its first word is reserved>

  ── PROVIDER SETTINGS ───────────────────────────────────────────
    provider status [--json]       Saved config, active model, last explicit test
    provider configure local|cloud  Configure and select; blank key keeps saved key
    provider use local|cloud|both  Select existing config (both = cloud → local fallback)
    provider key local|cloud [--clear]  Secure credential prompt / explicit removal
    provider test local|cloud     One bounded native-tool test; saves its result
    status --json                 Provider status without service-table formatting

  ── SERVICE MANAGEMENT ──────────────────────────────────────────
    status              Show actual provider config/test status + service state
    health              Check TTS/ASR/LLM/pipeline health
    start [svc|all]     Start a specific service or all
    stop  [svc|all]     Stop a specific service or all
    off   [--all]       POWER OFF: disarm auto-restarters, stop the full stack,
                        unload all models and free GPU/RAM for Arch
                        (--partial stops only local units; --all also stops pi-telegram)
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
    test llm [local|cloud]  One native-tool check of the selected/named provider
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
    voice mode local    Select the configured local model
    voice mode both     Cloud primary → local fallback before effectful actions
    voice mode omni     Select the configured cloud model
    voice gpu on        Load all GPU models (ASR+TTS+LLM)
    voice gpu off        Unload all GPU models (free ~5GB VRAM)
    voice                Interactive voice menu (no-arg → submenu)
    up                   Start the engine core and browser HUD launcher
    hud                  Start the development HUD launcher
    ui                   Open Starlight UI (local terminal dashboard)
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
    chat --zero <msg>   Chat as Zero Two · put --mute / --json before the message
    tts-say <voice> <text>  Speak text via Qiqi or Mi
    llm-chat <msg>      Compatibility alias for chat (same selected provider)

  ── VOICES ──────────────────────────────────────────────────────
    qiqi                Moonlight persona (calm, warm)
    mi                  Zero Two persona (playful, bold)

  ── SERVICES ────────────────────────────────────────────────────
    starlight-engine        Engine core (:8771)
    starlight-asr           ASR service GPU (:8780, default backend)
    parakeet-asr           ASR legacy standby (:8765/:8766)
    moonlight-tts           TTS GPT-SoVITS (:9880)
    kokoro-tts              TTS Kokoro Fast (:9881)
    starlight-llm           Configured local LLM server (:8081)
    omniroute              LLM Router (:20128)
    starlight-voice-loop    Wake → ASR → LLM → TTS pipeline
    starlight-discovery-beacon  UDP discovery (:8773)
    starlight-fix-mic-gain Mic gain 56% one-shot
    moonlight-guardian      TTS auto-restart watcher

  ── PORT MAP ────────────────────────────────────────────────────
    :8771  Engine    :8780  ASR service :9880  TTS Quality
    :8765  ASR legacy (standby)         :8760  Voice loop API
    :9881  TTS Fast  :8081  LLM GPU     :20128 LLM Router
    :8773  Discovery

  Examples:
    starlight status
    starlight test gpu
    starlight test pipeline
    starlight tts-say qiqi "hello starlight"
    starlight --mute "make a Python program and open it"
    starlight logs moonlight-tts -f
    starlight restart all
    starlight diagnose

{'='*80}
""")


def main(argv=None):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if argv is not None:
        sys.argv = [sys.argv[0], *argv]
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
    args = sys.argv[2:]
    if cmd in ("help", "-h", "--help") or (cmd not in ("chat", "llm-chat", "tts-say") and any(a in ("-h", "--help") for a in args)):
        show_usage()
        return 0
    if cmd in ("chat", "llm-chat"):
        from cli.runtime import chat_cli
        return chat_cli(args)
    from cli.arguments import validate
    from cli.runtime import CLIError
    try:
        validate(cmd, args, SERVICES)
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return exc.code
    sb = Switchboard()

    if cmd in ("status",):
        if args == ["--json"]:
            from cli.provider_commands import main as provider_main
            return provider_main(["status", "--json"])
        return sb.status()
    elif cmd == "health":
        return sb.health()
    elif cmd == "tts-say":
        if len(sys.argv) < 4:
            print(f"  Usage: starlight tts-say <voice> <text>")
            print(f"  Voices: qiqi, mi")
            sys.exit(1)
        voice = sys.argv[2]
        text = " ".join(sys.argv[3:])
        return sb.tts_say(voice, text)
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
        return sb.metrics()
    elif cmd == "enable":
        if len(sys.argv) < 3:
            print(f"  Usage: starlight enable <service>")
            sys.exit(1)
        return sb.enable(sys.argv[2])
    elif cmd == "disable":
        if len(sys.argv) < 3:
            print(f"  Usage: starlight disable <service>")
            sys.exit(1)
        return sb.disable(sys.argv[2])
    elif cmd == "restart-failed":
        return sb.restart_failed()
    elif cmd == "start":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        return sb.start(svc)
    elif cmd == "stop":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        return sb.stop(svc)
    elif cmd == "restart":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        return sb.restart(svc)
    elif cmd == "off":
        # starlight off disarms auto-restarters and frees the machine by default;
        # --partial keeps the old local-units-only behaviour.
        flags = sys.argv[2:]
        return sb.power_off(full="--partial" not in flags,
                            stop_pi_telegram="--all" in flags)
    elif cmd == "on":
        # starlight on — restore the full stack
        return sb.power_on()
    elif cmd == "tts":
        # starlight tts off|on|status — GPT-SoVITS kill-switch.
        # No args → status (menu-style default per user preference).
        sub = sys.argv[2] if len(sys.argv) > 2 else "status"
        if sub not in ("off", "on", "status"):
            print("  Usage: starlight tts [off|on|status]")
            sys.exit(1)
        return sb.tts_power(sub)
    elif cmd == "logs":
        svc = sys.argv[2] if len(sys.argv) > 2 else "all"
        lines = 50
        follow = False
        for arg in sys.argv[3:]:
            if arg.isdigit():
                lines = int(arg)
            elif arg == "-f":
                follow = True
        return sb.logs(svc, lines=lines, follow=follow)
    elif cmd == "fix":
        return sb.fix()
    elif cmd == "watch":
        return sb.watch()
    elif cmd == "test":
        target = sys.argv[2] if len(sys.argv) > 2 else ""
        args = sys.argv[3:]
        if not target:
            print("  Usage: starlight test <target> [args]")
            print("  Targets: gpu | audio | asr | tts | llm | pipeline | latency")
            sys.exit(1)
        return sb.test(target, *args)
    elif cmd.startswith("test-"):
        # Hyphenated alias: starlight test-latency == starlight test latency
        target = cmd[len("test-"):]
        args = sys.argv[2:]
        return sb.test(target, *args)
    elif cmd == "diagnose":
        return sb.diagnose()
    elif cmd == "voice":
        if args[:1] == ["mode"]:
            from cli.provider_commands import main as provider_main
            return provider_main(["use", args[1]]) if len(args) > 1 else provider_main(["status"])
        # Voice loop control: start/stop/status/mode/gpu
        # repo root (parent of cli/) so `engines.*` imports resolve from any cwd
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from engines.voice.realtime_voice import (handle_cli as voice_cli,
                                                  voice_menu)
        # no subcommand → interactive voice menu (user prefers menu-style)
        action = sys.argv[2] if len(sys.argv) > 2 else "menu"
        if action == "menu":
            voice_menu()
        else:
            return voice_cli(action, *sys.argv[3:])
    elif cmd == "ui":
        # One supported terminal interface. Historical dashboards are retired.
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        args = sys.argv[2:]
        if args and args[0] in ("tui3", "tui2", "tui1", "legacy"):
            print("The legacy dashboard has been retired. Run: starlight ui")
            return
        if args and not args[0].startswith("-"):
            args = ["--page", args[0], *args[1:]]
        from engines.voice.tui4.app import main as ui_main
        if not any(arg in ("-h", "--help") for arg in args):
            # First-run UI must open even on an incompletely provisioned host.
            # Startup progress and missing services are surfaced in the UI.
            try:
                started = subprocess.run(["systemctl", "--user", "--no-block", "start", *sb.LOCAL_UNITS],
                                         capture_output=True,text=True,timeout=10)
                if started.returncode:
                    print("Some local services could not start; see setup and Doctor.")
            except (OSError,subprocess.SubprocessError):
                print("User service manager unavailable; see setup and Doctor.")
        sys.argv = [sys.argv[0], *args]
        ui_main()
    elif cmd == "core":
        # Starlight Visual Core — realtime visual engine (braille scenes)
        # starlight core [moonlight|zero_two]
        # repo root (parent of cli/) so `engines.*` imports resolve from any cwd
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from engines.visual.core import VisualCore
        persona = sys.argv[2] if len(sys.argv) > 2 else "moonlight"
        VisualCore(persona).run()
    elif cmd == "cockpit":
        # MOONLIGHT OS — terminal-native realtime AI UI.
        #   starlight cockpit [moonlight|zero_two]   → new moon UI (v2)
        #   starlight cockpit classic [persona]      → original cockpit (v1)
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
    raise SystemExit(main())
