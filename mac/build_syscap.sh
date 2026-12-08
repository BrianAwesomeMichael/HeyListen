#!/bin/bash
# Builds the system-audio helper into heylisten/bin/heylisten-syscap (needs the Xcode command line
# tools: `xcode-select --install`).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="$HERE/../heylisten/bin"
mkdir -p "$OUT"
swiftc -O -target "$(uname -m)-apple-macos14.2" \
    -framework CoreAudio -framework AudioToolbox \
    "$HERE/syscap/main.swift" -o "$OUT/heylisten-syscap"
codesign --force --sign - "$OUT/heylisten-syscap" 2>/dev/null || true
echo "Built $OUT/heylisten-syscap"
