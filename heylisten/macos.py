"""macOS glue, with ctypes only (no extra packages): the global hotkey, the app's name and
Dock icon, starting at login, and where screenshots are saved.

Everything here is a no-op (or returns None) on other systems."""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

IS_MAC = sys.platform == "darwin"

# ---- Objective-C runtime --------------------------------------------------------------------
_objc = None


def _runtime():
    global _objc
    if _objc is None:
        _objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")
        _objc.objc_getClass.restype = ctypes.c_void_p
        _objc.objc_getClass.argtypes = [ctypes.c_char_p]
        _objc.sel_registerName.restype = ctypes.c_void_p
        _objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return _objc


def _send(obj, selector: str, *args, restype=ctypes.c_void_p, argtypes=()):
    """[obj selector:args…] (arm64 needs the exact argument types, so give them)."""
    rt = _runtime()
    fn = ctypes.cast(rt.objc_msgSend, ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes))
    return fn(obj, rt.sel_registerName(selector.encode()), *args)


def _cls(name: str):
    return _runtime().objc_getClass(name.encode())


def _nsstring(text: str):
    return _send(_cls("NSString"), "stringWithUTF8String:", text.encode("utf-8"), argtypes=(ctypes.c_char_p,))


def set_app_name(name: str = "HeyListen") -> None:
    """Show "HeyListen" in the menu bar and Dock instead of "Python". Call before the
    QApplication is made."""
    if not IS_MAC:
        return
    try:
        bundle = _send(_cls("NSBundle"), "mainBundle")
        info = _send(bundle, "localizedInfoDictionary") or _send(bundle, "infoDictionary")
        if info:
            for key in ("CFBundleName", "CFBundleDisplayName"):
                _send(info, "setObject:forKey:", _nsstring(name), _nsstring(key),
                      restype=None, argtypes=(ctypes.c_void_p, ctypes.c_void_p))
    except Exception as exc:
        log.debug("Could not set the app name: %s", exc)


def set_dock_name(name: str = "HeyListen") -> None:
    """The name in the Dock, Cmd+Tab and Force Quit: HeyListen, not "python". Python isn't an app
    bundle, so this tells LaunchServices directly (what Java's -Xdock:name does). Call after the
    QApplication is made. If macOS ever drops the call, the name just stays "python"."""
    if not IS_MAC:
        return
    try:
        ls = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
                                     "LaunchServices.framework/LaunchServices")
        cf = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        ls._LSGetCurrentApplicationASN.restype = ctypes.c_void_p
        ls._LSSetApplicationInformationItem.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                                        ctypes.c_void_p, ctypes.c_void_p]
        key = ctypes.c_void_p.in_dll(ls, "_kLSDisplayNameKey").value
        asn = ls._LSGetCurrentApplicationASN()
        if asn and key:
            text = cf.CFStringCreateWithCString(None, name.encode("utf-8"), 0x08000100)   # UTF-8
            ls._LSSetApplicationInformationItem(-2, asn, key, text, None)               # -2: this session
    except Exception as exc:
        log.debug("Could not set the Dock name: %s", exc)


REGULAR, ACCESSORY = 0, 1   # NSApplicationActivationPolicy


_dock_image = None


def _icon_image():
    """HeyListen.app's icon as an NSImage (None when the app isn't built)."""
    global _dock_image
    if _dock_image is None:
        app = app_bundle()
        icns = app / "Contents" / "Resources" / "HeyListen.icns" if app else None
        if icns is not None and icns.exists():
            img = _send(_cls("NSImage"), "alloc")
            _dock_image = _send(img, "initWithContentsOfFile:", _nsstring(str(icns)), argtypes=(ctypes.c_void_p,))
    return _dock_image


def set_dock_icon_visible(visible: bool) -> None:
    """A menu-bar app: no Dock icon while only the menu bar item is there; a Dock icon
    (and Cmd+Tab) while one of its windows is open, with HeyListen's icon (Python isn't
    an app bundle, so macOS would show a blank page)."""
    if not IS_MAC:
        return
    try:
        app = _send(_cls("NSApplication"), "sharedApplication")
        _send(app, "setActivationPolicy:", REGULAR if visible else ACCESSORY,
              restype=ctypes.c_bool, argtypes=(ctypes.c_long,))
        if visible:
            image = _icon_image()
            if image:
                _send(app, "setApplicationIconImage:", image, restype=None, argtypes=(ctypes.c_void_p,))
            _send(app, "activateIgnoringOtherApps:", True, restype=None, argtypes=(ctypes.c_bool,))
    except Exception as exc:
        log.debug("Could not change the Dock icon: %s", exc)


# ---- global hotkey (Carbon RegisterEventHotKey: no Accessibility permission needed) ----------
CONTROL_KEY, SHIFT_KEY, OPTION_KEY, CMD_KEY = 0x1000, 0x0200, 0x0800, 0x0100
KEY_SPACE = 49
HOTKEY_LABEL = "⌃⇧Space" if IS_MAC else "Ctrl+Shift+Space"


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
K_EVENT_CLASS_KEYBOARD = int.from_bytes(b"keyb", "big")
K_EVENT_HOTKEY_PRESSED = 5


class GlobalHotkey:
    """Ctrl+Shift+Space (⌃⇧Space) anywhere, even while the meeting app has focus.
    Runs `callback` on the main (Qt) thread."""

    def __init__(self, callback: Callable[[], None], key: int = KEY_SPACE,
                 modifiers: int = CONTROL_KEY | SHIFT_KEY):
        self.callback = callback
        self.key, self.modifiers = key, modifiers
        self._ref = ctypes.c_void_p()
        self._handler_ref = ctypes.c_void_p()
        self._c_handler = None

    def register(self) -> bool:
        if not IS_MAC or self._ref:
            return bool(self._ref)
        try:
            carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
            carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
            target = carbon.GetApplicationEventTarget()

            def on_event(_call_ref, _event, _user):
                try:
                    self.callback()
                except Exception:
                    log.exception("Hotkey action failed")
                return 0

            self._c_handler = _HANDLER(on_event)   # keep a reference: Carbon holds the pointer
            spec = _EventTypeSpec(K_EVENT_CLASS_KEYBOARD, K_EVENT_HOTKEY_PRESSED)
            carbon.InstallEventHandler.argtypes = [ctypes.c_void_p, _HANDLER, ctypes.c_uint32,
                                                   ctypes.POINTER(_EventTypeSpec), ctypes.c_void_p,
                                                   ctypes.POINTER(ctypes.c_void_p)]
            err = carbon.InstallEventHandler(target, self._c_handler, 1, ctypes.byref(spec), None,
                                             ctypes.byref(self._handler_ref))
            if err:
                log.warning("Hotkey: InstallEventHandler failed (%d)", err)
                return False
            carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID,
                                                   ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
            hk_id = _EventHotKeyID(int.from_bytes(b"HLsn", "big"), 1)
            err = carbon.RegisterEventHotKey(self.key, self.modifiers, hk_id, target, 0, ctypes.byref(self._ref))
            if err:
                log.warning("Hotkey %s is taken by another app (%d)", HOTKEY_LABEL, err)
                self._remove_handler(carbon)
                return False
            return True
        except Exception as exc:
            log.warning("Could not register the hotkey: %s", exc)
            return False

    def _remove_handler(self, carbon) -> None:
        if self._handler_ref:
            carbon.RemoveEventHandler.argtypes = [ctypes.c_void_p]
            carbon.RemoveEventHandler(self._handler_ref)
            self._handler_ref = ctypes.c_void_p()

    def unregister(self) -> None:
        if not IS_MAC or not (self._ref or self._handler_ref):
            return
        carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
        if self._ref:
            carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
            carbon.UnregisterEventHotKey(self._ref)
            self._ref = ctypes.c_void_p()
        self._remove_handler(carbon)


# ---- start at login (a LaunchAgent) ---------------------------------------------------------
LAUNCH_AGENT_LABEL = "com.heylisten.app"


def launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def app_bundle() -> Path | None:
    """HeyListen.app, if HeyListen was started from it (or it is installed)."""
    exe = os.environ.get("HEYLISTEN_APP", "")
    if exe and Path(exe).is_dir():
        return Path(exe)
    for cand in (Path.home() / "Applications" / "HeyListen.app", Path("/Applications/HeyListen.app")):
        if cand.is_dir():
            return cand
    return None


def install_login_item(project_root: Path) -> str:
    """Start HeyListen quietly in the menu bar when you log in."""
    app = app_bundle()
    if app is not None:   # through the app, so macOS shows HeyListen's name in permission prompts
        args = ["/usr/bin/open", "-g", "-a", str(app), "--args", "--background"]
    else:
        args = [sys.executable, "-m", "heylisten", "--background"]
    plist = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": args,
        "WorkingDirectory": str(project_root),
        "RunAtLoad": True,
        "ProcessType": "Interactive",
    }
    path = launch_agent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        plistlib.dump(plist, f)
    return f"HeyListen will start in the menu bar when you log in.\nLaunch agent: {path}"


def uninstall_login_item() -> str:
    path = launch_agent_path()
    if path.exists():
        path.unlink()
        return f"Removed {path}"
    return "HeyListen was not set to start at login."


def login_item_installed() -> bool:
    return IS_MAC and launch_agent_path().exists()


# ---- screenshots ----------------------------------------------------------------------------
def screenshot_folder() -> Path | None:
    """Where ⌘⇧3 / ⌘⇧4 / ⌘⇧5 save (System Settings can move it; the Desktop by default)."""
    if not IS_MAC:
        return None
    try:
        out = subprocess.run(["defaults", "read", "com.apple.screencapture", "location"],
                             capture_output=True, text=True, timeout=3).stdout.strip()
        if out:
            p = Path(os.path.expanduser(out))
            if p.is_dir():
                return p
    except Exception:
        pass
    return Path.home() / "Desktop"


# ---- the captions window over full-screen meetings ------------------------------------------
CAN_JOIN_ALL_SPACES, FULL_SCREEN_AUXILIARY = 1 << 0, 1 << 8   # NSWindowCollectionBehavior


def float_over_fullscreen(win_id: int, on: bool = True) -> None:
    """Let an always-on-top window follow you to every Space, including a full-screen
    Zoom / Teams / Meet window. win_id: QWidget.winId() (an NSView pointer)."""
    if not IS_MAC or not win_id:
        return
    try:
        window = _send(ctypes.c_void_p(int(win_id)), "window")
        if window:
            _send(window, "setCollectionBehavior:", (CAN_JOIN_ALL_SPACES | FULL_SCREEN_AUXILIARY) if on else 0,
                  restype=None, argtypes=(ctypes.c_ulong,))
    except Exception as exc:
        log.debug("Could not float the window over full-screen apps: %s", exc)
