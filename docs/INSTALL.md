# 📖 Install

## 📦 What's in the repo vs what isn't

This repo is **code-only by design**. Model weights (multi-GB) are never committed — `.gitignore` blocks `*.pth *.bin *.onnx *.safetensors *.gguf *.ckpt` globally.

☁️ **Voice weights are backed up privately on HuggingFace:** `pankajis95/moonlight-tts-qiqi` · `pankajis95/moonlight-tts-mi`

---

## 1️⃣ Frontend modules (works anywhere with Node 18+)

```bash
git clone https://github.com/Starlightmii/starlight-engine.git
cd starlight-engine
npm install
npm i -g ./packages/cli
starlight hud          # 🎨 HUD dev server on :5199 (shows ENGINE OFFLINE without the core — by design)
```

---

## 2️⃣ Full engine (Linux host with the model stack)

🧾 Requirements: Python 3.10+ · Node 18+ · systemd user session · PipeWire

```bash
# 📦 model assets — symlink the live trees (see MANIFEST.md for the map)
ln -s ~/.hermes/moonlight-tts/qiqi_tts engines/tts/qiqi_tts
ln -s ~/.hermes/moonlight-tts/mi_tts   engines/tts/mi_tts

# 🚀 boot
starlight up           # or: python3 main.py engine
starlight status       # ✅ verify the 22-service table
```

🎛️ Services managed by the switchboard (systemd --user): `moonlight-tts` (:9880) · `starlight-asr` (:8765/:8766) · voice loop (:8760) · engine core (:8771) · dashboard (:4300) · watchdog · guardian · resource manager — `starlight status` lists them all.

---

## 3️⃣ Verify ✅

```bash
curl -s localhost:8760/health     # 🎤 {"status":"ok","running":true}
curl -s localhost:8771/health     # 🧠 engine core
curl -s localhost:9880/admin/state  # 🗣️ voices loaded
starlight cockpit                 # 🖥️ visual smoke test — 4 render modes
```

---

## 🚑 Troubleshooting

| Symptom | Fix |
|---|---|
| 🎨 HUD shows ENGINE OFFLINE | engine core not running → `starlight up` or `python3 main.py engine` |
| ⌨️ `starlight: command not found` after npm i -g | check `npm prefix -g`/bin is on PATH, or use `~/.local/bin/starlight` wrapper |
| 🐢 TTS cold start ~19s | `moonlight-tts-warmup.service` pre-fires first synth at boot |
| 🎮 VRAM pressure (6GB card) | quality governor (cockpit) + `resource_manager.py --watch` degrade gracefully |
| ☁️ HF upload fails with Xet network error | `HF_HUB_DISABLE_XET=1` (classic LFS path) |
