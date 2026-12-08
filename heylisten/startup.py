"""Start HeyListen in the tray when you sign in: a shortcut in the Startup folder on Windows,
a LaunchAgent on macOS."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .config import PROJECT_ROOT

SHORTCUT = "HeyListen.lnk"


def startup_folder() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def supported() -> bool:
    return sys.platform == "darwin" or bool(os.environ.get("APPDATA"))


def is_installed() -> bool:
    if sys.platform == "darwin":
        from .macos import login_item_installed
        return login_item_installed()
    try:
        return (startup_folder() / SHORTCUT).exists()
    except KeyError:
        return False


def install() -> str:
    if sys.platform == "darwin":
        from .macos import install_login_item
        return install_login_item(PROJECT_ROOT)
    if sys.platform != "win32":
        return "Only Windows and macOS are supported for now."
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")   # no console window
    target = pythonw if pythonw.exists() else exe
    link = startup_folder() / SHORTCUT
    ps = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:HL_LINK);"
        "$s.TargetPath = $env:HL_TARGET; $s.Arguments = '-m heylisten --background';"
        "$s.WorkingDirectory = $env:HL_DIR; $s.Description = 'HeyListen meeting assistant'; $s.Save()"
    )
    env = dict(os.environ, HL_LINK=str(link), HL_TARGET=str(target), HL_DIR=str(PROJECT_ROOT))
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, env=env)
    return f"HeyListen will start in the tray when you sign in to Windows.\nShortcut: {link}"


def uninstall() -> str:
    if sys.platform == "darwin":
        from .macos import uninstall_login_item
        return uninstall_login_item()
    link = startup_folder() / SHORTCUT
    if link.exists():
        link.unlink()
        return f"Removed {link}"
    return "HeyListen was not set to start with Windows."
