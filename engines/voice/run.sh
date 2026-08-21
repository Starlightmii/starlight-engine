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

# §debug faulthandler: dump ALL python thread stacks to stderr on fatal
# signals (SIGABRT/SIGSEGV) so the corrupting thread is identified.
exec "/run/media/starlight/Data Storage/MOONLIGHT V2/.venv/bin/python3" -u -X faulthandler /home/starlight/Projects/starlight/engines/voice/main.py "$@"
