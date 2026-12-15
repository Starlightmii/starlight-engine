#!/bin/sh
set -eu
cd "$(dirname "$0")"
dir="$HOME/.cache/starlight/native-aec"
umask 077
mkdir -p "$dir"
tmp=$(mktemp "$dir/.sidecar.XXXXXX")
trap 'rm -f "$tmp"' EXIT HUP INT TERM
cc -O2 -Wall -Wextra native_aec.c -o "$tmp" $(pkg-config --cflags --libs libpipewire-0.3)
chmod 700 "$tmp"
mv -f "$tmp" "$dir/sidecar"
printf '%s\n' "$dir/sidecar"
