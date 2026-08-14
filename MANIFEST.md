# Starlight Engine Asset Manifest

## Managed Assets (Symlinked from ~/.hermes)

| Project Path | Symlink Target | Size |
|---|---|---|
| engines/tts/qiqi_tts | ~/.hermes/moonlight-tts/qiqi_tts | ~5.4 GB |
| engines/tts/mi_tts | ~/.hermes/moonlight-tts/mi_tts | ~314 MB |
| engines/tts/server.py | ~/.hermes/moonlight-tts/moonlight_server.py | ~25 KB |
| engines/voice/*.py | ~/.hermes/moonlight-voice/*.py | ~120 KB total |
| personas/qiqi/config.yaml | ~/.hermes/moonlight-tts/qiqi_tts/config.yaml | ~600 B |
| personas/mi/config.yaml | ~/.hermes/moonlight-tts/mi_tts/config.yaml | ~600 B |

## Live Assets (On Data Disk)
| Project Path | Target | Purpose |
|---|---|---|
| memory/biometrics/starlight | /run/media/starlight/Data Storage/MOONLIGHT V2 | Speaker embeddings |
| engines/wake/models | /run/media/starlight/Data Storage/MOONLIGHT V2/wakeword_models | ONNX wake models |

## Key Paths
- TTS Server: http://localhost:9880
- ASR Server: ws://localhost:8765/ws
- LLM Gateway: http://localhost:20128/v1
- LLM Model: alive
- VRAM Budget: 5500 MB
- Qiqi FP16 VRAM: ~1.5 GB
- Mi FP16 VRAM: ~1.3 GB
- ASR FP16 VRAM: ~1.5 GB
- Total resident: ~4.3 GB