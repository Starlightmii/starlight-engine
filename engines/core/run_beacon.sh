#!/usr/bin/env bash
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
exec "${STARLIGHT_PYTHON:-/opt/starlight-venvs/moonlight-v2/bin/python3}" -u "$here/discovery_beacon.py" "$@"
