#!/usr/bin/env bash
# Starlight voice loop wrapper — avoids systemd path-with-space issue
#
# §fix heap-corruption mitigation (2026-08-22): voice-loop was dying with
# glibc "corrupted size vs. prev_size" → SIGABRT inside numpy arange malloc
# (multi-thread OpenBLAS + per-request thread pools on the hybrid CPU).
# Single BLAS thread + capped malloc arenas removes the race.
export OPENBLAS_NUM_THREADS=1
export OMP_NUM_THREADS=1
export MKL_NUM_THREADS=1
export MALLOC_ARENA_MAX=2
# Native PipeWire WebRTC AEC route (sidecar + barge-in); units set this too.
export STARLIGHT_EXPERIMENTAL_NATIVE_AEC="${STARLIGHT_EXPERIMENTAL_NATIVE_AEC:-1}"

# §debug faulthandler: dump ALL python thread stacks to stderr on fatal
# signals (SIGABRT/SIGSEGV) so the corrupting thread is identified.
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
exec "${STARLIGHT_PYTHON:-/opt/starlight-venvs/moonlight-v2/bin/python3}" -u -X faulthandler "$here/main.py" "$@"
