"""Starlight ASR service — dedicated Parakeet-Unified streaming service.

Entrypoint: `python -m asr_service.run` (sets PYTORCH_CUDA_ALLOC_CONF before torch).
`ASR_BACKEND=service` (this service, :8780) is the default since the engine +
TUI wiring (2026-10-16); `legacy` (parakeet :8765) stays selectable from
F5 ▸ PIPELINE ▸ ASR backend and via env/file overrides.
"""
