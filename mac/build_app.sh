#!/bin/bash
# Builds HeyListen.app (a small launcher for the Python app in this folder) into ~/Applications.
#
#   mac/build_app.sh                    uses ~/venvs/heylisten
#   HEYLISTEN_VENV=/path mac/build_app.sh
#   HEYLISTEN_APP_DIR=/Applications mac/build_app.sh
#
# The app runs the code in this folder, so `git pull` updates it without a rebuild. Rebuild after
# moving this folder or the virtual environment. Rebuilding makes macOS ask for the microphone
# and system audio permissions again (the app is signed locally, not by a developer ID).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
VENV="${HEYLISTEN_VENV:-$HOME/venvs/heylisten}"
DEST="${HEYLISTEN_APP_DIR:-$HOME/Applications}"
APP="$DEST/HeyListen.app"
VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -1)"
ARCH="$(uname -m)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

[[ -x "$VENV/bin/python" ]] || echo "warning: $VENV/bin/python not found yet (run mac/setup.sh)" >&2

# Helper first (the app carries its own copy, signed with it).
[[ -x "$ROOT/heylisten/bin/heylisten-syscap" ]] || "$HERE/build_syscap.sh"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

swiftc -O -target "$ARCH-apple-macos14.2" -framework AppKit \
    "$HERE/launcher/main.swift" -o "$APP/Contents/MacOS/HeyListen"
cp "$ROOT/heylisten/bin/heylisten-syscap" "$APP/Contents/MacOS/heylisten-syscap"

swift "$HERE/make_icon.swift" "$WORK/HeyListen.iconset"
iconutil -c icns "$WORK/HeyListen.iconset" -o "$APP/Contents/Resources/HeyListen.icns"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>              <string>HeyListen</string>
    <key>CFBundleDisplayName</key>       <string>HeyListen</string>
    <key>CFBundleIdentifier</key>        <string>com.heylisten.app</string>
    <key>CFBundleExecutable</key>        <string>HeyListen</string>
    <key>CFBundleIconFile</key>          <string>HeyListen</string>
    <key>CFBundlePackageType</key>       <string>APPL</string>
    <key>CFBundleShortVersionString</key><string>${VERSION}</string>
    <key>CFBundleVersion</key>           <string>${VERSION}</string>
    <key>LSMinimumSystemVersion</key>    <string>14.2</string>
    <key>LSUIElement</key>               <true/>
    <key>NSHighResolutionCapable</key>   <true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>HeyListen turns what is said in the room into live captions. Audio stays on this Mac.</string>
    <key>NSAudioCaptureUsageDescription</key>
    <string>HeyListen captions the other side of your calls (Zoom, Teams, Meet). Audio stays on this Mac.</string>
    <key>HLPython</key>                  <string>${VENV}/bin/python</string>
    <key>HLProjectRoot</key>             <string>${ROOT}</string>
</dict>
</plist>
EOF

codesign --force --sign - "$APP/Contents/MacOS/heylisten-syscap"
codesign --force --sign - --identifier com.heylisten.app "$APP"
echo "Built $APP"
