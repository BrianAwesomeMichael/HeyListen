#!/bin/bash
# HeyListen for macOS: one-time setup.
#
#   ./mac/setup.sh            Python environment, the system-audio helper, and HeyListen.app
#
# What it does:
#   1. Gets Python 3.12 with uv if there is no Python 3.11+ (uv itself comes from PyPI).
#   2. Makes a virtual environment in ~/venvs/heylisten (outside Dropbox: the models are large).
#   3. Installs HeyListen with the Mac extras (MLX Whisper on the Apple GPU).
#   4. Builds the system-audio helper (Swift, Core Audio process taps; needs Xcode command line tools).
#   5. Builds HeyListen.app in ~/Applications.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
VENV="${HEYLISTEN_VENV:-$HOME/venvs/heylisten}"

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }

if [[ "$(uname)" != "Darwin" ]]; then
    echo "This script is for macOS. On Windows, see README.md." >&2
    exit 1
fi

# ---- 1. Python 3.11+ -------------------------------------------------------------------------
find_python() {
    for p in python3.13 python3.12 python3.11 python3; do
        if command -v "$p" >/dev/null 2>&1 &&
           "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
            command -v "$p"
            return 0
        fi
    done
    return 1
}

if [[ ! -x "$VENV/bin/python" ]]; then
    say "Making the Python environment in $VENV"
    mkdir -p "$(dirname "$VENV")"
    if PY="$(find_python)"; then
        "$PY" -m venv "$VENV"
    else
        # No Python 3.11+: get one with uv (https://docs.astral.sh/uv/), installed from PyPI with
        # the Mac's own Python 3.9 into a small private folder.
        UV="$(command -v uv || true)"
        if [[ -z "$UV" ]]; then
            say "No Python 3.11 or newer found: getting one with uv"
            BOOT="$(dirname "$VENV")/.heylisten-uv"
            [[ -x "$BOOT/bin/uv" ]] || { /usr/bin/python3 -m venv "$BOOT" && "$BOOT/bin/pip" install -q uv; }
            UV="$BOOT/bin/uv"
        fi
        "$UV" venv --python 3.12 --seed "$VENV"
    fi
fi

# ---- 2. HeyListen and its packages ----------------------------------------------------------
say "Installing HeyListen and its packages (the first time takes a few minutes)"
"$VENV/bin/python" -m pip install --upgrade pip >/dev/null
"$VENV/bin/python" -m pip install -e "$ROOT[mac,dev]"

# ---- 3. System-audio helper ------------------------------------------------------------------
say "Building the system-audio helper"
"$HERE/build_syscap.sh"

# ---- 4. The app ------------------------------------------------------------------------------
say "Building HeyListen.app"
"$HERE/build_app.sh"

say "Done."
cat <<EOF
Open HeyListen from ~/Applications (or Spotlight), or from a terminal:
    $VENV/bin/python -m heylisten --listen

The first time it listens, macOS asks for the microphone and for "System Audio Recording"
(to hear the other side of a call). Allow both. If you said no, turn them on in
System Settings > Privacy & Security > Microphone / Screen & System Audio Recording.
EOF
