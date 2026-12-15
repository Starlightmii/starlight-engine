#!/bin/sh
set -eu
if ! command -v python3 >/dev/null 2>&1; then
    printf '%s\n' 'Orbit needs Python 3.9+; no dependencies were installed.' >&2
    exit 127
fi
case $0 in
    */*) dir=${0%/*} ;;
    *) dir=. ;;
esac
if [ ! -f "$dir/starlight-orbit-demo.py" ]; then
    printf '%s\n' 'Keep orbit-demo.sh alongside starlight-orbit-demo.py.' >&2
    exit 1
fi
exec python3 "$dir/starlight-orbit-demo.py" "$@"
