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
import logging
import os
import subprocess
import time
import tempfile
from pathlib import Path
import urllib.request

# ── Measured constants (RTX 3050 6GB, this machine) ────────────────────────
# 2026-09-24 aligned to nvidia-smi per-process truth (task-2):
#   llama-server 794 MB (weights+CUDA), warm GPT-SoVITS voice ~1500 MB clean,
#   ASR Parakeet FP16+WS 1322–1504 MB. Budget line: master.yaml 5500 MB.
log = logging.getLogger("vram_budget")
# Clean-boot cost of one warm GPT-SoVITS voice (measured ~1500). Under heavy
# back-to-back synthesis the process creeps to 2900-3700 MB (torch pool
# retention); moonlight_server now calls empty_cache() after every synth
# (D1 fix 2026-09-25), so budget the clean number — the 1-voice + ASR + full
# 32k KV regime (user policy) depends on it.
TTS_VOICE_MB = 1500
ASR_MB = 1400           # Parakeet FP16 + WS server (measured 1322–1504)
LLM_BASE_MB = 1860      # MiniCPM5-2B Q4_K_M weights + CUDA overhead (measured 2026-09-25)
# ── KV bytes/token, DERIVED from the unit file (step 2b, 2026-10-17) ────────
# DRIFT BUG THIS FIXES: this constant was hardcoded to the q4_0 figure
# (12096) while services/starlight-llm.service actually runs -ctk q8_0
# -ctv q8_0. That made the governor believe it had ~1.8x more KV budget than
# really existed, i.e. it would hand out a ctx that could not fit.
#
# Measured on this machine (VRAM slope, same weights, only ctx changed):
#     ctx 16384 -> llama-server 1828 MiB
#     ctx 32768 -> llama-server 2206 MiB   => +378 MiB / 16384 tok
#                 = 24,215 B/token effective
#     ctx 65536 -> fails to load (VRAM bound)
# The pure KV tensor math for q8_0 is 42 * 256 * 2 * 1.0 = 21,504 B/token, so
# real allocation carries ~1.126x overhead (unified KV + flash-attn
# workspace). The factor is applied below rather than pretending the tensor
# math is the whole cost.
#
# WHY PARSE THE UNIT INSTEAD OF AN ENV VAR: this llama.cpp build IGNORES
# LLAMA_ARG_CTK / LLAMA_ARG_CTV (measured: env q4_0 and env q8_0 both gave
# 2132 MiB = default f16, vs 1828 MiB for the CLI q8_0). The ExecStart flags
# are therefore the only working source of truth, so the governor reads the
# same file the unit runs from and can never drift from it.
KV_BYTES_PER_ELEM = {           # bytes per cached scalar, llama.cpp ggml types
    "f32": 4.0, "f16": 2.0, "bf16": 2.0,
    "q8_0": 1.0, "q8_1": 1.0625, "q8_2": 1.125, "q8_3": 1.1875,
    "q5_0": 0.6875, "q5_1": 0.6875,
    "q4_1": 0.5625, "q4_0": 0.5625,
}
# measured effective-vs-tensor overhead (24,215 / 21,504), rounded to 1.126
KV_ALLOC_OVERHEAD = 1.126
# engines/voice/vram_budget.py -> repo root is two levels up. Derived from
# __file__ so it is correct at import time (the module-level REPO below is
# defined further down the file and cannot be used up here).
_HERE = os.path.dirname(os.path.abspath(__file__))
LLM_UNIT_FILE = os.path.join(os.path.dirname(os.path.dirname(_HERE)),
                            "services", "starlight-llm.service")
# verified from models/MiniCPM5-2B-Q4_K_M.gguf metadata:
#   llama.block_count=42  head_count=16  head_count_kv=2  key_length=128
#   -> n_embd_gqa = head_count_kv * key_length = 256
_GGUF_N_LAYER = 42
_GGUF_EMBD_GQA = 256


def kv_type_from_unit(path: str | None = None) -> tuple[str, str]:
    """(k_type, v_type) actually passed to llama-server by the unit file.

    This is the single source of truth: services/starlight-llm.service,
    following its ExecStart launcher (engines/llm/run.sh) when the unit
    delegates. It is parsed (not re-declared) so editing the launch
    cannot desync the budget. Falls back to ("q8_0", "q8_0") only when
    the flags cannot be found.
    """
    import re

    def grab(text):
        k = re.search(r"(?<![\w-])-ctk\s+(\S+)", text)
        v = re.search(r"(?<![\w-])-ctv\s+(\S+)", text)
        if k and v:
            return (k.group(1).rstrip(".,;"), v.group(1).rstrip(".,;"))
        return None

    def strip_comments(fh):
        return "\n".join(line for line in fh if not line.lstrip().startswith("#"))

    try:
        with open(path or LLM_UNIT_FILE, encoding="utf-8") as fh:
            text = strip_comments(fh)
    except Exception:
        log.warning("cannot read %s; assuming q8_0 KV", LLM_UNIT_FILE)
        return "q8_0", "q8_0"
    found = grab(text)
    if found:
        return found
    # The unit delegates ExecStart to a launcher script (engines/llm/run.sh);
    # the actual -ctk/-ctv flags live there now.
    m = re.search(r"^ExecStart=\s*(\S+)", text, re.M)
    if m:
        try:
            launcher = m.group(1)
            # A shipped unit can still mention the original install prefix.
            # Price the launcher from this checkout, even with another copy
            # installed. Explicit external unit paths remain authoritative.
            if (os.path.abspath(path or LLM_UNIT_FILE) == LLM_UNIT_FILE
                    and launcher.endswith("/engines/llm/run.sh")):
                sibling = os.path.join(os.path.dirname(_HERE), "llm", "run.sh")
                if os.path.isfile(sibling):
                    launcher = sibling
            with open(launcher, encoding="utf-8") as fh:
                found = grab(strip_comments(fh))
            if found:
                return found
        except Exception:
            pass
    return "q8_0", "q8_0"


def kv_bytes_per_token(n_layer: int | None = None,
                       embd_gqa: int | None = None,
                       k_type: str | None = None,
                       v_type: str | None = None) -> int:
    """Bytes of VRAM per context token, for the unit's actual KV type."""
    kt, vt = (k_type, v_type) if k_type else kv_type_from_unit()
    per = KV_BYTES_PER_ELEM.get(kt, 1.0) + KV_BYTES_PER_ELEM.get(vt, 1.0)
    nl = n_layer or _GGUF_N_LAYER
    eg = embd_gqa or _GGUF_EMBD_GQA
    return int(round(nl * eg * per * KV_ALLOC_OVERHEAD))


def refresh_kv_constant() -> int:
    """Recompute KV_BYTES_PER_TOKEN from the live unit. Returns the value."""
    global KV_BYTES_PER_TOKEN
    meta = _llm_metadata()
    if meta:
        KV_BYTES_PER_TOKEN = kv_bytes_per_token(n_layer=meta[0],
                                                embd_gqa=meta[1])
    else:
        KV_BYTES_PER_TOKEN = kv_bytes_per_token()
    return KV_BYTES_PER_TOKEN


# value derived from the unit file's current -ctk/-ctv (q8_0), with the
# measured 1.126 allocation overhead. Call refresh_kv_constant() to re-read.
KV_BYTES_PER_TOKEN = kv_bytes_per_token()
# MiniCPM5 (openbmb/MiniCPM5-2B-GGUF, measured from llama-server verbose):
# 42 layers, embd 2048, 16 heads / 2 KV heads -> embd_gqa 256;
# 2*42*256*9/16 = 12096 B/token. n_ctx_train 131072 (native, no YaRN worry).
# 1 voice: KV 740MB -> 65k tokens of room, clamp to 32768 = 396MB used.
# 2 voices: KV -760MB -> floor 8192 (96MB). If reverted to Qwen3.5-0.8B:
# 16128 B/token, LLM_BASE_MB 794.
# 2026-10-17: 32768 -> 16384. The voice loop keeps at most 8-16 messages
# of history (voice_loop _depth), i.e. 2-4k tokens, so 32k was ~8x more
# context than she ever uses. The VRAM is worth more as KV precision:
# q8_0 KV at 16k costs the same as q4_0 at 32k and attends more faithfully,
# which is what actually improves her answers.
CTX_BASE = 16384        # full-budget context (matches starlight-llm.service)
CTX_MIN = 8192          # floor: offline fallback still needs a few turns
# SAFE RESERVE (2026-10-17, user: "don't hoard VRAM, just keep enough that
# a TTS voice change can't crash everything"). Loading a second GSV-Lite
# voice transiently needs ~700-900MB on top of the resident one, and that
# is exactly how the ASR ended up stuck in `waiting_vram` earlier (and the
# engine core-dumped mid-inference). So the budget keeps this much free
# after LLM + ASR + the resident voice; the LLM may not spend it.
try:                       # generated from config/budget.yaml (step 8a)
    from budget_env import TTS_SWAP_RESERVE_MIB as _RESERVE
    TTS_SWAP_RESERVE_MIB = _RESERVE
except Exception:          # generated file missing -> keep the measured value
    TTS_SWAP_RESERVE_MIB = 900
RESTART_IDLE_S = 60
UPSCALE_DWELL_S = 25  # only raise ctx after voices settled low for this long     # only restart llama-server when it's been idle this long

REPO = str(Path(__file__).resolve().parents[2])
ENV_FILE = REPO + "/config/llm_ctx.env"
MASTER_YAML = REPO + "/config/master.yaml"
LLM_HEALTH = "http://127.0.0.1:8081/health"
LLM_PROPS = "http://127.0.0.1:8081/props"
ASR_HEALTH = "http://127.0.0.1:8780/health/ready"  # admin port — 8765 (WS) 426s /health
STATE = {"voices": -1, "asr": None, "ctx": None,
         "low_t": 0.0, "stable_t": 0.0}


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
        log.debug("policy_mb probe failed, using default", exc_info=True)
    return _nvidia_total_mb() - 644


def _ctx_for(kv_mb: int, n_layer: int, embd_gqa: int) -> int:
    """q4_0 KV bytes/token = n_layer * embd_gqa * 2(K+V) * 9/8. Guarded."""
    try:
        per_tok = kv_bytes_per_token(n_layer=n_layer, embd_gqa=embd_gqa)
        if per_tok <= 0:
            return CTX_BASE
        return max(CTX_MIN, min(CTX_BASE, int(kv_mb * 2**20 / per_tok)))
    except Exception:
        return CTX_MIN


def asr_up() -> bool:
    """Probe residency only for an explicitly managed local ASR endpoint.

    Remote health is not local GPU residency. Unknown/corrupt configuration
    cannot silently substitute a different local service.
    """
    try:
        from asr_watchdog import asr_target
        url, unit = asr_target()
        if not url or unit is None:
            return False
    except Exception:
        return False
    try:
        with urllib.request.urlopen(url, timeout=2):
            return True
    except urllib.error.HTTPError:
        return True  # local 503 loading/warming may already hold model memory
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
        log.debug("llm /props metadata unavailable, using constant", exc_info=True)
    return None


def _kv_budget_mb(asr: bool) -> int:
    asr_mb = ASR_MB if (STATE["asr"] if STATE["asr"] is not None else asr) else 0
    # never hand the KV cache below the TTS swap reserve: a voice change
    # must not be able to starve ASR/LLM on a 6GB card
    floor = TTS_SWAP_RESERVE_MIB
    return max(floor, _policy_mb() - asr_mb
               - STATE["voices"] * TTS_VOICE_MB - LLM_BASE_MB)


def context_limit() -> int:
    try:
        import yaml
        with open(MASTER_YAML) as f:
            cap=int(yaml.safe_load(f).get("system",{}).get("llm_context_max",CTX_BASE))
        return max(CTX_MIN,min(CTX_BASE,cap))
    except Exception:
        return CTX_BASE


def applied_context() -> int | None:
    try:
        with urllib.request.urlopen(LLM_PROPS,timeout=2) as resp:
            props=json.loads(resp.read())
        n=props.get("default_generation_settings",{}).get("n_ctx")
        return int(n) if n else None
    except Exception:
        return None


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
        per_tok = kv_bytes_per_token(n_layer=n_layer, embd_gqa=embd_gqa)
    ctx = CTX_MIN
    try:
        if per_tok > 0:
            ctx = max(CTX_MIN, min(context_limit(), int(kv_mb * 2**20 / per_tok)))
    except (ZeroDivisionError, ValueError, OverflowError):
        ctx = CTX_MIN
    return {"policy_mb": policy, "asr_mb": ASR_MB if asr else 0,
            "tts_mb": voices * TTS_VOICE_MB, "llm_base_mb": LLM_BASE_MB,
            "kv_mb": kv_mb, "ctx_tokens": ctx, "voices": voices, "asr": asr}


def desired_ctx(voices: int) -> int:
    return budget(voices)["ctx_tokens"]


def write_env(ctx: int) -> bool:
    path=Path(ENV_FILE)
    temp=None
    try:
        value=f"LLAMA_ARG_CTX_SIZE={int(ctx)}\n"
        if path.exists() and path.read_text()==value:
            return True
        with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,delete=False) as fh:
            temp=Path(fh.name)
            fh.write(value)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp,path)
        return True
    except (OSError,ValueError):
        return False
    finally:
        if temp:
            try: temp.unlink(missing_ok=True)
            except OSError: pass


def _slots_idle():
    try:
        with urllib.request.urlopen(LLM_PROPS.rsplit("/",1)[0]+"/slots",timeout=2) as response:
            slots=json.load(response)
        return isinstance(slots,list) and bool(slots) and all(
            x.get("is_processing") is False for x in slots if isinstance(x,dict)
        ) and all(isinstance(x,dict) for x in slots)
    except Exception:
        return False


def _llm_idle_s() -> float:
    """Seconds since last local-LLM use (realtime_voice timestamp, if importable)."""
    try:
        from realtime_voice import _last_local_llm_use
        return time.time() - _last_local_llm_use
    except Exception:
        return 0.0


_MANAGED_CHECK = {"at": -1000.0, "allowed": False}

def managed_context_allowed() -> bool:
    """Respect explicit context flags and external/manual systemd units."""
    now=time.monotonic()
    if now-_MANAGED_CHECK["at"]<10:
        return _MANAGED_CHECK["allowed"]
    allowed=False
    try:
        import re
        result=subprocess.run(["systemctl","--user","show","starlight-llm",
                               "-p","ActiveState","-p","ExecStart","-p","EnvironmentFiles"],
                              capture_output=True,text=True,timeout=2,check=True)
        fields=dict(line.split("=",1) for line in result.stdout.splitlines() if "=" in line)
        cmd=fields.get("ExecStart","")
        # A command-line context takes precedence over LLAMA_ARG_CTX_SIZE.
        # Even when it names our original GGUF, the governor must not
        # continuously rewrite the env and restart that manually pinned model.
        explicit=bool(re.search(r"(?:^|\s)(?:-c|--ctx-size)(?:[=\s]|$)",cmd))
        allowed=(fields.get("ActiveState")=="active" and bool(cmd)
                 and str(ENV_FILE) in fields.get("EnvironmentFiles","")
                 and not explicit)
    except (OSError,subprocess.SubprocessError,ValueError):
        pass
    _MANAGED_CHECK.update(at=now,allowed=allowed)
    return allowed

def _restart_llm() -> bool:
    try:
        subprocess.run(["systemctl", "--user", "restart", "starlight-llm"],
                       capture_output=True, text=True, timeout=30, check=True)
        return True
    except Exception:
        return False


def reconcile(voices: int, log_event=None, force: bool=False) -> dict | None:
    """Persist desired context, distinguish applied context, retry deferred changes."""
    mono=time.monotonic()
    if mono-STATE.get("last_applied_probe",-1000)>=10:
        STATE["last_applied_probe"]=mono
        STATE["applied_ctx"]=applied_context()
    prev=STATE.get("ctx")
    if force or voices!=STATE.get("voices") or mono-STATE.get("last_budget_probe",-1000)>=30 or prev is None:
        b=budget(voices)
        STATE["last_budget_probe"]=mono
        target=b["ctx_tokens"]
        if prev is not None and target>prev and not force:
            since=STATE.setdefault("upscale_since",mono)
            if mono-since<UPSCALE_DWELL_S:
                return None
        else:
            STATE.pop("upscale_since",None)
        if target!=prev or STATE.get("write_failed"):
            if not write_env(target):
                STATE["write_failed"]=True
                return None
            STATE["write_failed"]=False
        STATE.update(ctx=target,voices=voices,asr=b["asr"])
    if STATE.get("write_failed"):
        return None
    target=STATE.get("ctx")
    applied=STATE.get("applied_ctx")
    if target is None or applied is None or applied==target:
        return None
    # No restarts on speculative health or while a server slot is processing.
    # Retry a deferred resize after idleness instead of losing it forever.
    if mono-STATE.get("last_restart_attempt",-1000)<60 or _llm_idle_s()<=RESTART_IDLE_S:
        return None
    if not _slots_idle():
        return None
    STATE["last_restart_attempt"]=mono
    success=_restart_llm()
    ev={"event":"kv_resize","ctx_from":applied,"ctx_to":target,
        "voices":voices,"applied":"restart_requested" if success else "restart_failed"}
    STATE["last_applied_probe"]=-1000
    if log_event:
        log_event("kv_resize",ev)
    return ev


if __name__ == "__main__":
    # Self-check: the two policy states + ASR-absent variant (server offline
    # here → constant KV_BYTES_PER_TOKEN path; live /props only refines it).
    one = budget(1, asr=True)
    two = budget(2, asr=True)
    assert one["ctx_tokens"] == context_limit(), one      # 1 voice → full 32k
    # MiniCPM5-2B: base 1860 MB, 12096 B/token. 1 voice → 740 MB KV → ~64k
    # tokens, clamps to CTX_BASE. 2 voices → KV negative → hard floor CTX_MIN.
    assert two["ctx_tokens"] == CTX_MIN, two
    noasr = budget(1, asr=False)
    assert noasr["kv_mb"] == one["kv_mb"] + ASR_MB
    print(f"1 voice: {one['kv_mb']}MB KV → ctx {one['ctx_tokens']}")
    print(f"2 voices: {two['kv_mb']}MB KV → ctx {two['ctx_tokens']}  (downsized)")
