#!/usr/bin/env bash
# Starlight Engine • Linux installer. Run from a checkout or as a downloaded script.
set -Eeuo pipefail
umask 077

repo_url=https://github.com/Starlightmii/starlight-engine.git
ref=main
destination=""
runtime=""
assume_yes=0
check=0
open_setup=0
plain=0
preview=0
sound=0
full=0
declare -a engine_args=()

usage() {
    cat <<'HELP'
Starlight Engine | Orbit Setup
Usage: bash install.sh [options]
  --check                local preflight only; no writes or downloads
  --yes                  install the terminal UI without asking
  --path ABSOLUTE_PATH   checkout destination for a downloaded installer
  --python ABSOLUTE_PATH reuse a Python 3.11 environment with UI dependencies
  --open                 after setup, open the onboarding UI without starting services
  --plain                no color or animation (also honors NO_COLOR)
  --preview              launch the offline Orbit 2.9 guided demo; no installation
  --sound                opt in to original Orbit audio cues (interactive only)
  --reduced-motion       alias for --plain on the real installer
  --ref TAG_OR_BRANCH    reviewed Git ref for a downloaded bootstrap
  --full -- OPTIONS…     explicitly install/start local voice services using supplied
                         runtimes and model paths; see docs/INSTALL.md
  -h, --help             show this page

Default installs the terminal app, not model weights or system services.
Requires Linux, Bash, and Python 3.11. A downloaded installer also requires Git.
HELP
}
fail() { printf 'Setup stopped: %s\n' "$*" >&2; exit 1; }
while (($#)); do
    case "$1" in
        -h|--help) usage; exit 0 ;;
        --yes) assume_yes=1 ;;
        --check) check=1 ;;
        --plain|--reduced-motion) plain=1 ;;
        --preview) preview=1 ;;
        --sound) sound=1 ;;
        --ref) (($# > 1)) || fail "--ref needs a value"; ref=$2; shift ;;
        --open) open_setup=1 ;;
        --path) (($# > 1)) || fail "--path needs a value"; destination=$2; shift ;;
        --python) (($# > 1)) || fail "--python needs a value"; runtime=$2; shift ;;
        --full)
            full=1; shift
            [[ "${1:-}" == -- ]] || fail "use --full -- followed by install-local.py options"
            shift; engine_args=("$@"); break ;;
        *) fail "unknown option: $1 (see --help)" ;;
    esac
    shift
done
[[ $(uname -s) == Linux ]] || fail "this installer targets Linux."
if (( preview )); then
    (( ! (check || full || open_setup) )) || fail "--preview cannot be combined with real setup options."
    preview_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
    [[ -f "$preview_root/scripts/orbit/starlight-orbit-demo.py" ]] || fail "clone the reviewed repository before running --preview."
    declare -a preview_args=(--guided)
    (( sound == 0 )) || preview_args+=(--sound)
    (( plain == 0 )) || preview_args+=(--plain)
    exec python3 -B "$preview_root/scripts/orbit/starlight-orbit-demo.py" "${preview_args[@]}"
fi
[[ "$ref" != -* ]] || fail "invalid Git ref."
if [[ $ref != main ]]; then
    command -v git >/dev/null || fail "Git is required for --ref."
    git check-ref-format --allow-onelevel "$ref" >/dev/null || fail "invalid Git ref."
fi
(( EUID != 0 )) || fail "run as your desktop user, without sudo."
[[ -z $destination || $destination == /* ]] || fail "--path must be absolute."
[[ -z $runtime || $runtime == /* ]] || fail "--python must be absolute."
(( ! (check && open_setup) )) || fail "--check cannot be combined with --open."
(( ! (full && open_setup) )) || fail "use starlight ui after a full engine installation."

tty=0
if [[ -t 1 && -n ${TERM:-} && ${TERM:-} != dumb && ! -v NO_COLOR ]] && (( ! plain )); then tty=1; fi
accent='' dim='' reset=''
if (( tty )); then
    accent=$'\033[1;96m'; dim=$'\033[38;5;111m'; reset=$'\033[0m'
fi
job=''
scratch=''
clone_stage=''
created_env=''
complete=0
cleanup() {
    local code=$?
    if [[ -n $job ]]; then kill "$job" 2>/dev/null || :; wait "$job" 2>/dev/null || :; fi
    if [[ -n $scratch ]]; then rm -rf -- "$scratch"; fi
    if [[ -n $clone_stage ]]; then rm -rf -- "$clone_stage"; fi
    # Keep a newly installed environment only after launcher registration.
    if [[ -n $created_env ]] && (( ! complete )); then rm -rf -- "$created_env"; fi
    if (( tty )); then printf '\033[?25h'; fi
    return "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Keep live install output in terminal history. The bar is a scanner, not a guessed percent.
if (( tty )); then
    printf '%s\n' "   ${dim}·      ╭──────────╮${reset}" \
        "      ${accent}───┤  ◉  ◌   ├───  STARLIGHT // ORBIT${reset}" \
        "         ${dim}╰──────────╯     LIVE INSTALL CHANNEL${reset}" ""
else
    printf '%s\n' "   ◌  STARLIGHT  /  O R B I T" "      Linux setup · Moonlight / Zero Two" ""
fi
cue() {
    # Cues are explicitly opt-in, run only during real interactive setup,
    # and use the exact Orbit 2.9 in-memory audio bank after source acquisition.
    if (( sound && tty && ! check )) && [[ -n ${root:-} && -f $root/scripts/orbit/live-cue.py ]]; then
        python3 -B "$root/scripts/orbit/live-cue.py" "$1" || :
    fi
}
step() {
    if (( tty )); then
        local -a phase_ink=($'\033[38;5;81m' $'\033[38;5;141m' $'\033[38;5;213m' $'\033[38;5;85m')
        accent=${phase_ink[$((10#$1-1))]}
        printf '%s  [ %s ]  %s%s\n' "$accent" "$1" "$2" "$reset"
    else
        printf '  %s  %s\n' "$1" "$2"
    fi
}
spin() {
    local label=$1 log_file=$2 status=0 i=0 start_s=$SECONDS tailspace trail head
    shift 2
    local -a frames=('⠁' '⠉' '⠋' '⠛' '⠟' '⠿' '⠾' '⠶' '⠦' '⠤' '⠠')
    if (( ! tty )); then
        "$@" >"$log_file" 2>&1 || { status=$?; tail -n 26 -- "$log_file" >&2; return "$status"; }
        printf '    OK  %s\n' "$label"
        return
    fi
    "$@" >"$log_file" 2>&1 & job=$!
    printf '\033[?25l'
    while kill -0 "$job" 2>/dev/null; do
        head=$((i % 13))
        if (( head > 6 )); then head=$((12-head)); fi
        printf -v trail '%*s' "$head" ''
        printf -v tailspace '%*s' "$((6-head))" ''
        printf '\r\033[2K%s    %s  %s%s◇%s  %s%s  ·  %02ds%s' \
            "$accent" "${frames[i%11]}" "$dim" "${trail// /─}" "${tailspace// /─}" \
            "$accent" "$label" "$((SECONDS-start_s))" "$reset"
        i=$((i+1)); sleep .08
    done
    wait "$job" || status=$?
    job=''
    printf '\r\033[2K\033[?25h'
    if (( status )); then tail -n 26 -- "$log_file" >&2; return "$status"; fi
    printf '%s    ✓  %s%s\n' "$accent" "$label" "$reset"
}

checkout_ready() {
    [[ -f $1/main.py && -f $1/scripts/install-launcher.sh && -f $1/bin/starlight &&
       -f $1/config/voice-runtime.txt && -f $1/engines/voice/tui4/app.py ]]
}
local_script=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
if [[ -f "$local_script/main.py" ]]; then
    checkout_ready "$local_script" || fail "this checkout is missing installer files."
    [[ -z $destination ]] || fail "--path applies only to an installer downloaded outside the checkout."
    root=$local_script
else
    home_data=${XDG_DATA_HOME:-$HOME/.local/share}
    [[ $home_data == /* ]] || home_data=$HOME/.local/share
    root=${destination:-$home_data/starlight-engine}
    root=${root%/}
    [[ $root == /* && $root != / && $root != "$HOME" ]] || fail "choose a dedicated installation directory."
    if [[ -e $root || -L $root ]]; then
        if [[ -L $root ]] || ! checkout_ready "$root"; then fail "destination already exists and is not a complete Starlight checkout: $root"; fi
        root=$(cd -- "$root" && pwd -P)
    fi
fi

if [[ -n $runtime ]]; then
    py=$runtime
elif [[ -x "$root/.venv/bin/python" ]]; then
    py=$root/.venv/bin/python
else
    py=$(command -v python3.11 || command -v python3 || :)
fi
if [[ -z $py || ! -x $py ]] || ! "$py" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 11))'; then
    fail "install Python 3.11 and its venv support, or pass --python /path/to/python3.11."
fi
if [[ ! -d $root ]]; then command -v git >/dev/null || fail "Git is required to fetch the checkout."; fi
if (( full )); then
    if ! command -v systemctl >/dev/null || ! command -v systemd-analyze >/dev/null; then
        fail "the local voice stack needs a systemd user session."
    fi
fi

step 01 "Flight check"
printf '    Source checkout : %s\n    Python          : %s\n' "$root" "$py"
if (( full )); then
    printf '    Profile         : local voice stack (provided models, starts user services)\n'
else
    printf '    Profile         : terminal app (no models, no service changes)\n'
fi

if (( check )); then
    if (( full )); then
        checkout_ready "$root" || fail "full preflight requires an existing checkout."
        for arg in "${engine_args[@]}"; do
            case "$arg" in --bootstrap-voice|--bootstrap-voice=*) fail "full --check requires an existing --voice-python runtime." ;; esac
        done
        exec "$py" "$root/scripts/install-local.py" --check "${engine_args[@]}"
    fi
    printf '    Check complete. No files or services changed.\n'
    exit 0
fi

if (( ! assume_yes )); then
    if ! ( : </dev/tty ) 2>/dev/null; then fail "no interactive terminal; use --yes to confirm."; fi
    printf '\n    Proceed with this setup? [y/N] ' >/dev/tty
    IFS= read -r response </dev/tty || exit 1
    case "$response" in y|Y|yes|YES|Yes) ;; *) printf '    Cancelled. Nothing changed.\n'; exit 0 ;; esac
fi
scratch=$(mktemp -d)
cue start
if [[ ! -d $root ]]; then
    step 02 "Acquiring source"
    parent=$(dirname -- "$root")
    mkdir -p -- "$parent"
    clone_stage=$(mktemp -d -- "$parent/.starlight-clone.XXXXXXXX")
    spin "Getting the GitHub checkout" "$scratch/git" git clone --depth 1 --branch "$ref" -- "$repo_url" "$clone_stage/repo" ||
        fail "could not clone GitHub. Check the connection and repository access."
    checkout_ready "$clone_stage/repo" || fail "this branch does not contain the complete installer yet."
    mv -T --no-clobber -- "$clone_stage/repo" "$root"
    [[ ! -d $clone_stage/repo ]] || fail "destination appeared during installation; nothing was overwritten."
    root=$(cd -- "$root" && pwd -P)
else
    step 02 "Using the existing checkout unchanged"
fi

if (( full )); then
    step 03 "Provisioned voice stack"
    "$py" "$root/scripts/install-local.py" "${engine_args[@]}"
    printf '\n    Local voice setup finished. Run: starlight ui\n'
    exit 0
fi

cue transfer
step 03 "Preparing the terminal runtime"
if [[ -z $runtime && ! -x "$root/.venv/bin/python" ]]; then
    [[ ! -e "$root/.venv" && ! -L "$root/.venv" ]] || fail "existing .venv is incomplete; use --python with a working runtime."
    [[ -f "$root/scripts/storage_guard.py" ]] || fail "storage guard missing from checkout."
    "$py" -B -c 'import sys; sys.path.insert(0, sys.argv[1]); from storage_guard import require_space; require_space(sys.argv[2], 2*1024**3)' "$root/scripts" "$root/.venv" ||
        fail "insufficient storage reserve for a new environment; reuse a prepared runtime."
    mkdir -- "$root/.venv"
    created_env=$root/.venv
    spin "Creating an isolated Python environment" "$scratch/venv" "$py" -m venv "$created_env" ||
        fail "Python venv or ensurepip is missing or failed."
    py=$created_env/bin/python
    spin "Installing pinned runtime packages" "$scratch/pip" "$py" -m pip --disable-pip-version-check --no-input install --requirement "$root/config/voice-runtime.txt" ||
        fail "Python dependencies could not be installed; see the pip output above."
else
    printf '    Reusing the existing Python environment.\n'
fi

cue verify
step 04 "Verifying and registering"
# Exercise the exact UI entry point in help mode; switchboard skips service autostart.
spin "Checking the terminal UI entry point" "$scratch/ui" "$py" "$root/main.py" ui --help ||
    fail "the selected Python environment cannot open the UI."
STARLIGHT_PYTHON="$py" bash "$root/scripts/install-launcher.sh"
complete=1
cue done
bin=${STARLIGHT_BIN_DIR:-$HOME/.local/bin}/starlight
printf '\n%s    ◉  STARLIGHT TERMINAL APP READY%s\n' "$accent" "$reset"
printf '       Launcher: %s\n       Local inference is not installed by this profile.\n' "$bin"
printf '       Next: starlight ui  ·  use F6 to see what is ready\n'
if [[ ":$PATH:" != *":$(dirname -- "$bin"):"* ]]; then
    printf '       Launcher directory is not on PATH; run the full path above.\n'
fi

if (( open_setup )); then
    if [[ ! -t 1 ]] || ! ( : </dev/tty ) 2>/dev/null; then fail "--open needs an interactive terminal."; fi
    cd -- "$root"
    "$py" -m engines.voice.tui4.app --setup </dev/tty
fi

