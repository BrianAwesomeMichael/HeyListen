"""Words that depend on the system HeyListen runs on (Windows or macOS)."""

from __future__ import annotations

import sys

IS_MAC = sys.platform == "darwin"

OS_NAME = "macOS" if IS_MAC else "Windows"
THIS_COMPUTER = "this Mac" if IS_MAC else "this PC"            # "nothing leaves this PC"
ON_THIS_COMPUTER = f"on {THIS_COMPUTER}"
PASSWORD_STORE = "your Mac's Keychain" if IS_MAC else "Windows Credential Manager"
HOTKEY_LABEL = "⌃⇧Space" if IS_MAC else "Ctrl+Shift+Space"
SCREENSHOT_KEYS = "⌘⇧4 or ⌃⌘⇧4" if IS_MAC else "Win+Shift+S"
TRAY = "menu bar" if IS_MAC else "tray"
START_AT_LOGIN = "Start at login" if IS_MAC else "Start with Windows"
START_AT_LOGIN_LONG = (f"Start HeyListen when you log in (quietly, in the {TRAY})" if IS_MAC
                       else "Start HeyListen when Windows starts (quietly, in the tray)")
GPU_NAME = "GPU" if IS_MAC else "graphics card"
