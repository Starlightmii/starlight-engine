#!/usr/bin/env python3
"""VRAM budget governor — leftover VRAM becomes the local LLM's KV cache.

User workflow (2026-09-23): one TTS voice at a time. Stack on the 6GB card:
  TTS voices (2200 MB each, measured) + Parakeet ASR (1500 MB, measured FP16)
  + local llama-server base (850 MB, measured 794 incl. overhead) + KV cache.
  KV budget = policy line − stack. If a 2nd voice loads → low VRAM → ctx
  downsized (floor 8192) + TUI event + spoken alert.

llama-server can't shrink KV at runtime (upstream: grow-only --kv-dynamic,
shrink = restart) — so the desired ctx is written to config/llm_ctx.env
(EnvironmentFile of starlight-llm.service) and applied by restarting the
unit. The LLM is on-demand + idle-stopped, so most transitions apply for
free on the next start; a restart is only forced when the server is running
AND idle >60s (never mid-generation).
"""
import json
import subprocess
import time
import urllib.request

# ── Measured constants (RTX 3050 6GB, this machine) ────────────────────────
TTS_VOICE_MB = 2200     # one warm GPT-SoVITS voice
ASR_MB = 1500           # Parakeet FP16 + WS server
LLM_BASE_MB = 850       # Qwen3.5-0.8B Q4_K_M weights + CUDA overhead (794 meas.)
KV_BYTES_PER_TOKEN = 16128  # q4_0/q4_0 KV: 28 layers * 512 embd_gqa * 1.125 B
CTX_BASE = 32768        # full-budget context (existing unit flag)
CTX_MIN = 8192          # floor: offline fallback still needs a few turns
RESTART_IDLE_S = 60     # only restart llama-server when it's been idle this long

REPO = "/home/starlight/Projects/starlight"
ENV_FILE = REPO + "/config/llm_ctx.env"
MASTER_YAML = REPO + "/config/master.yaml"
LLM_HEALTH = "http://127.0.0.1:8081/health"
LLM_PROPS = "http://127.0.0.1:8081/props"
ASR_HEALTH = "http://127.0.0.1:8765/health"
STATE = {"voices": -1, "asr": None, "ctx": None}


def _nvidia_total_mb() -> int:
    try:
        out = subprocess.run(
            ["/usr/bin/nvidia-smi", "--query-gpu=memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5).stdout.strip()
        return int(float(out.splitlines()[0]))
    except Exception:
        return 6144


def _policy_mb() -> int:
    """Existing system.vram_budget_mb policy line (5500) — keep in sync."""
    try:
        import yaml
        with open(MASTER_YAML) as f:
            v = yaml.safe_load(f).get("system", {}).get("vram_budget_mb")
            if v:
                return int(v)
    except Exception:
        pass
    return _nvidia_total_mb() - 644


def _ctx_for(kv_mb: int, n_layer: int, embd_gqa: int) -> int:
    """q4_0 KV bytes/token = n_layer * embd_gqa * 2(K+V) * 9/8. Guarded."""
    try:
        per_tok = n_layer * embd_gqa * 2 * 9 // 8
        if per_tok <= 0:
            return CTX_BASE
        return max(CTX_MIN, min(CTX_BASE, int(kv_mb * 2**20 / per_tok)))
    except Exception:
        return CTX_MIN


def asr_up() -> bool:
    try:
        with urllib.request.urlopen(ASR_HEALTH, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def llm_running() -> bool:
    try:
        with urllib.request.urlopen(LLM_HEALTH, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _llm_metadata() -> tuple[int, int] | None:
    """(n_layer, n_embd_gqa) from live /props — refines the KV constant."""
    try:
        with urllib.request.urlopen(LLM_PROPS, timeout=3) as resp:
            p = json.loads(resp.read())
        m = p.get("model", p)
        n_layer, n_head = m.get("n_layer"), m.get("n_head")
        n_head_kv, n_embd = m.get("n_head_kv"), m.get("n_embd")
        if n_layer and n_head and n_head_kv and n_embd:
            return int(n_layer), int(n_embd) * int(n_head_kv) // int(n_head)
    except Exception:
        pass
    return None


def _kv_budget_mb(asr: bool) -> int:
    asr_mb = ASR_MB if (STATE["asr"] if STATE["asr"] is not None else asr) else 0
    return _policy_mb() - asr_mb - STATE["voices"] * TTS_VOICE_MB - LLM_BASE_MB


def budget(voices: int, asr: bool | None = None) -> dict:
    """The stack math: policy line → minus components → ctx tokens."""
    if asr is None:
        asr = asr_up()
    policy = _policy_mb()
    kv_mb = policy - (ASR_MB if asr else 0) - voices * TTS_VOICE_MB - LLM_BASE_MB
    md = _llm_metadata() if llm_running() else None
    per_tok = KV_BYTES_PER_TOKEN
    if md:
        n_layer, embd_gqa = md
        per_tok = n_layer * embd_gqa * 2 * 9 // 8
    ctx = CTX_MIN
    try:
        if per_tok > 0:
            ctx = max(CTX_MIN, min(CTX_BASE, int(kv_mb * 2**20 / per_tok)))
    except (ZeroDivisionError, ValueError, OverflowError):
        ctx = CTX_MIN
    return {"policy_mb": policy, "asr_mb": ASR_MB if asr else 0,
            "tts_mb": voices * TTS_VOICE_MB, "llm_base_mb": LLM_BASE_MB,
            "kv_mb": kv_mb, "ctx_tokens": ctx, "voices": voices, "asr": asr}


def desired_ctx(voices: int) -> int:
    return budget(voices)["ctx_tokens"]


def write_env(ctx: int) -> bool:
    try:
        with open(ENV_FILE, "w") as f:
            f.write(f"LLAMA_ARG_CTX_SIZE={ctx}\n")
        return True
    except OSError:
        return False


def _llm_idle_s() -> float:
    """Seconds since last local-LLM use (realtime_voice timestamp, if importable)."""
    try:
        from realtime_voice import _last_local_llm_use
        return time.time() - _last_local_llm_use
    except Exception:
        return 1e9


def _restart_llm() -> bool:
    try:
        subprocess.run(["systemctl", "--user", "restart", "starlight-llm"],
                       capture_output=True, text=True, timeout=30)
        return True
    except Exception:
        return False


def reconcile(voices: int, log_event=None, force: bool = False) -> dict | None:
    """Recompute the KV budget for the current voice count; downsize/restore
    ctx when it changed. Cheap when nothing changed (no HTTP in that path).
    Returns the event dict when a transition happened."""
    if voices == STATE["voices"] and not force:
        return None
    prev_ctx = STATE["ctx"]
    STATE["voices"] = voices
    b = budget(voices)
    STATE["asr"] = b["asr"]
    if prev_ctx is None:
        STATE["ctx"] = b["ctx_tokens"]  # first observation — adopt, no spam
        write_env(b["ctx_tokens"])
        return None
    if b["ctx_tokens"] == prev_ctx and not force:
        return None
    STATE["ctx"] = b["ctx_tokens"]
    write_env(b["ctx_tokens"])
    ev = {"event": "kv_resize", "ctx_from": prev_ctx, "ctx_to": b["ctx_tokens"],
          "kv_mb": b["kv_mb"], "voices": voices, "policy_mb": b["policy_mb"]}
    if llm_running():
        if _llm_idle_s() > RESTART_IDLE_S:
            ev["applied"] = "restart" if _restart_llm() else "restart_failed"
        else:
            # busy — idle watchdog stop will free it; next on-demand start
            # reads the env file, so the size applies with zero extra work.
            ev["pending"] = "applies_on_next_start"
    else:
        ev["applied"] = "next_start"
    if log_event:
        log_event("kv_resize", ev)
    return ev


if __name__ == "__main__":
    # Self-check: the two policy states + ASR-absent variant (server offline
    # here → constant KV_BYTES_PER_TOKEN path; live /props only refines it).
    one = budget(1, asr=True)
    two = budget(2, asr=True)
    assert one["ctx_tokens"] == CTX_BASE, one      # 1 voice → full 32k
    assert two["ctx_tokens"] == CTX_MIN, two       # 2 voices → floor 8k
    noasr = budget(1, asr=False)
    assert noasr["kv_mb"] == one["kv_mb"] + ASR_MB
    print(f"1 voice: {one['kv_mb']}MB KV → ctx {one['ctx_tokens']}")
    print(f"2 voices: {two['kv_mb']}MB KV → ctx {two['ctx_tokens']}  (downsized)")
