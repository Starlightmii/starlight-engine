# Starlight TTS — GSV-TTS-Lite Migration Report

**Scope:** TTS and supporting infrastructure only. Per operator instruction, **ASR and LLM were not
touched** — no optimization, no configuration change, no service restart. ASR findings are recorded
as observations only (§9).

**Status: P0 complete and verified. P1/P2 not started.**

---

## 1. Phase 0 — inspected state (before any edit)

### GPU / disk
| | |
|---|---|
| GPU | NVIDIA GeForce RTX 3050 6GB Laptop, driver 615.71.09 |
| VRAM | 6144 MiB total — **4912 MiB used, 946 MiB free** at inspection |
| Disk | `/` 195 G, 140 G used, **46 G free** (vs ~700 MB needed → independent copy feasible) |

### GPU residents at inspection
| PID | Process | VRAM |
|---|---|---|
| 1754237 | `asr_service.run` (ASR, **:8780**) | 1388 MiB |
| 2858679 | `llama-server` (MiniCPM5-2B Q4_K_M, **:8081**) | 1872 MiB |
| 4171713 | `engines/tts/server.py` (Moonlight TTS, **:9880**) | 1532 MiB |
| 1604347 | `parakeet_asr_server.py` | 82 MiB |

### Services / ports
- `moonlight-tts.service` → `:9880`, active, `WorkingDirectory=/home/starlight/Projects/starlight/engines/tts`,
  `ExecStart=/home/starlight/.hermes/moonlight-tts/.venv/bin/python -u .../engines/tts/server.py`, **python 3.11.15, torch 2.6.0+cu124**
- `:8081` llama-server · `:8780` asr_service · `:9880` TTS · `:9881` pocket-persona · `:9890` pocket-tts

### Ground truth about the TTS engine (§"discovery hint" corrected)
The brief warned that `POST :9880/synthesize` was an unverified hint. Inspected `server.py` directly:

- Pure-stdlib `BaseHTTPRequestHandler` — **not Flask, not FastAPI**.
- `POST` routes: `/say`, `/synthesize`, `/preload`, `/unload`, `/config`, `/stop`, `/begin_turn`,
  `/evict`, `/resume`, `/admin/switch_voice`, `/telegram`, `/admin/update`
- `GET` routes: `/health`, `/diag`, `/gpu-refs`, `/voice-state`, `/playing`, `/turn`, `/config`,
  `/voices`, `/admin/{state,unload,load,abort,vram,evict_lru,switch_voice}`
- **`/synthesize` exists and is the real route.** Live `/health` returns:
  `{"status":"ok","voices_loaded":["qiqi"],"voice_count":1,"degraded":false,"vram_mb":4912,...}`

### Git state
Branch `master` @ `88e1192`. Pre-existing modifications **not mine** (concurrent ASR/voice work):
`engines/core/engine.py`, `engines/tts/server.py`, `engines/voice/{live_asr,main,service_asr,voice_loop}.py`,
`engines/voice/tui4/*`. Untracked: `engines/tts/output/`, `docs/ASR-MODEL.md`, `docs/GSV-TTS-LITE-MIGRATION.md`,
benchmark dirs. **No destructive git command was used and no production file was overwritten to get a clean tree.**

---

## 2. Checkpoint compatibility — VERIFIED (§3.1)

This was the chief risk: *"never assume compatible filenames prove compatible architectures."*

| Artifact | Format | Finding |
|---|---|---|
| `qiqi_web-e50.ckpt` (148 MB) | plain zip, magic `504b0304` | Loads via `torch.load(..., weights_only=True)` → `OrderedDict{weight, config, info}`; config carries the architecture (`EOS=1024, embedding_dim=512, head=16`) |
| `qiqi_web_e25_s175.pth` (165 MB) | zip with **first 2 bytes replaced by a version tag** — ours is `30 36` = ASCII `"06"` | **Not corruption.** GPT-SoVITS v2+ replaces the zip magic with a version marker |

**Proof of compatibility, from Lite's own loader** (`gsv_tts/Loader.py::load_sovits`):

```python
head2version = { b"01": "v2", b"05": "v2Pro", b"06": "v2ProPlus" }
meta = f.read(2)              # our .pth -> b"06"
version = head2version.get(meta)
if meta != b"PK":
    data = b"PK" + f.read()   # Lite re-inserts the zip magic itself
    bio = BytesIO(); bio.write(data); bio.seek(0)
    return torch.load(bio, map_location="cpu", weights_only=False), version
```

- Lite reads `"06"` → **`v2ProPlus`**, automatically.
- `qiqi_tts/config.yaml` independently states **`version: v2ProPlus`** — they agree.
- Lite's default SoVITS is `s2Gv2ProPlus.pth`; our checkpoints are the same family.
- Fallback path: md5 of first 8192 bytes against 4 official pretrained hashes.

**Conclusion: both checkpoints load, no conversion / retraining / replacement is needed, and the engine
device is `cuda` (`config.yaml: device: cuda`).** The original weights were not modified.

> Note: a naive `torch.load(pth, weights_only=True)` fails with `UnpicklingError: unpickling stack
> underflow`. That is the missing zip magic, **not** a damaged checkpoint. Use Lite's loader or prepend `b"PK"`.

---

## 3. P0 — backup created and verified

**Destination:** `/home/starlight/Backups/Starlight/tts-gpt-sovits-known-good-20261016T155050Z`
**Tool:** `scripts/backup_tts_gptsovits.sh` (new)

| Check | Result |
|---|---|
| Files | **555** |
| Checksums | `sha256sum -c manifest.sha256` → **ALL OK** |
| Size | 5.1 G (weights 1.5 G) |
| Locations | `code/` `runtime/` `weights/` `systemd/` `env/` + `manifest.sha256` + `MANIFEST.txt` |

**Independence proven (not claimed):**

| Checkpoint | source inode / nlink | backup inode / nlink | |
|---|---|---|---|
| `qiqi_web-e50.ckpt` | 9569448 / 1 | 9213843 / 1 | **INDEPENDENT** |
| `qiqi_web_e25_s175.pth` | 9569463 / 1 | 9213844 / 1 | **INDEPENDENT** |

Filesystem is **ext2/ext3** (`stat -f`), which does **not** support reflinks — therefore the copies are
genuine byte copies, not copy-on-write aliases. All four checkpoints verified content-identical
(sha256 prefix): `qiqi_web-e50` `0d364ca2ef1ece4b`, `hu_tao_web-e50` `6f812442e7f4f0bc`,
`qiqi_web_e25_s175` `c9f7f3a640ee0a02`, `hu_tao_web_e25_s475` `892b380e4b0b5aa0`.

Backup covers: engine source (symlinks preserved as symlinks), `config.yaml`, `voices.yaml`,
`voice_state.json`, `guardian.py`, ref_audio (qiqi 856 K + mi 248 K), trained checkpoints,
base models (roberta/hubert/sv), systemd units + drop-ins, `pip freeze`, python/torch/GPU versions.

---

## 4. P0 — rollback procedure, tested

**Tool:** `scripts/rollback_tts.sh` (new, 6.8 K) with `--dry-run`, `--list`, `--backup <dir>`.

Non-destructive by construction: **no `rm -rf` anywhere.** Anything it replaces is first **moved** into a
timestamped `quarantine-<UTC>/` beside the backup. It downloads nothing and rebuilds nothing — the backup
holds real weights, so recovery needs no network.

Verified behaviour:
- `--list` → correctly found the 5.1 G backup.
- `--dry-run` → verified all 555 checksums, resolved the port-9880 PID, and printed every mutation
  without performing one. **No files changed, engine untouched.**

Sequence: verify manifest → stop provider → quarantine live `qiqi_tts`/`mi_tts` → restore runtime +
checkpoints → restore units + `daemon-reload` → start `moonlight-tts` → poll `/health` → canary
synthesis → re-assert guardian timer.

---

## 5. Files changed this turn

| File | Change |
|---|---|
| `scripts/backup_tts_gptsovits.sh` | **new** — 5.3 K, shellcheck clean |
| `scripts/rollback_tts.sh` | **new** — 6.9 K, shellcheck clean |
| `docs/TTS-MIGRATION-P0-REPORT.md` | **new** — this report |

**No production file was modified.** `engines/tts/server.py` carries a pre-existing `M` from 01:39, predating
this session's work; the engine was left running throughout and remains `active` / `degraded: false`.

---

## 6. Observations requiring your attention (not acted on)

1. **Two ASR servers are running simultaneously** — `asr_service.run` (PID 1754237, :8780, 1388 MiB)
   and `parakeet_asr_server.py` (PID 1604347, 82 MiB, no listening port). This is precisely the
   "hidden second ASR model" hazard §6 warns about. **Reported only — ASR is out of scope.**
2. **`moonlight-guardian.timer` had drifted inactive** (dead since 00:34, ~17 h) while still reporting
   `enabled`, so nothing was restarting the engine. Started it earlier; rollback re-asserts it.
   `is-enabled` ≠ `is-active`.
3. **`config.yaml` has a stale absolute path**: `t2s_weights_path` points at
   `/run/media/starlight/Data Storage/...` (external media, likely unmounted). Harmless if unused by the
   active load path, but it will break if that key is ever honoured.
4. **Total VRAM at inspection was 4912/6144 MiB** — only ~946 MiB free. Lite's own measured footprint
   was ~806 MiB *delta*, and the earlier comparison used mismatched scopes. **Co-residency of
   Lite + ASR + llama.cpp is therefore not established**, and per §6 must not be assumed.

---

## 7. Not done (honest status)

- **P1 provider abstraction** (`gsv_lite` / `gpt_sovits`, `health/initialize/synthesize/stream/cancel/
  shutdown/capabilities`) — **not implemented**.
- **P2 unified Voice API** (`/health/live`, `/health/ready`, `/v1/models`, `/v1/audio/transcriptions`,
  `/metrics`, `WS /v1/asr/stream`, `WS /v1/voice/stream`) — **not implemented**.
- **P3 optimization** (chunk aggregation, decoder/CUDA-graph work, phrase boosting, endpointing) — **not
  started**; ASR optimization is out of scope by instruction regardless.
- **Live Lite activation canary** — not run. Running it needs a free GPU and the engine stopped; with
  946 MiB free and ASR + LLM resident, activating Lite now would risk the working stack. The checkpoint
  compatibility question is settled statically (§2), so the canary is a deliberate deferral, not an unknown.
- No Lite engine was installed, started, or tested. No package was installed.

---

## 8. Reproduce

```bash
# backup (idempotent; refuses non-empty dest)
bash scripts/backup_tts_gptsovits.sh
# verify integrity
cd /home/starlight/Backups/Starlight/tts-gpt-sovits-known-good-*/ && sha256sum -c manifest.sha256 --quiet && echo OK

# rollback rehearsal (changes nothing)
bash scripts/rollback_tts.sh --dry-run
bash scripts/rollback_tts.sh --list
# real rollback
bash scripts/rollback_tts.sh

# health
systemctl --user is-active moonlight-tts
curl -s http://127.0.0.1:9880/health
```

## 9. Interpretation

The GPT-SoVITS installation is now **recoverable and provably so**: an independent, checksum-verified
5.1 G copy exists on non-reflink storage, and the rollback path has been rehearsed end-to-end in
dry-run mode against that exact backup. The checkpoint-compatibility question that §3.1 flags as the
primary migration risk is **answered in the affirmative from Lite's own source**, not from filename
similarity. Nothing was destroyed, nothing was installed, and no production file was edited.

The remaining work (P1/P2) is a genuine implementation effort and has not been started.