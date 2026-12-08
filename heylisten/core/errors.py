"""Short, plain-English error messages for the screen. The full details go to
the log file (heylisten.log in the data folder, capped at about 3 MB)."""

from __future__ import annotations

import logging
import socket
import urllib.error

from ..osnames import OS_NAME

MAX_LEN = 140


def _short(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_LEN else text[: MAX_LEN - 1].rstrip() + "…"


def friendly(exc: BaseException, what: str = "") -> str:
    """One readable sentence for exc. `what` is the thing that failed, e.g. "calendar"."""
    name = type(exc).__name__
    msg = str(exc)
    if what == "calendar":
        if isinstance(exc, urllib.error.HTTPError):
            if exc.code == 404:
                return ("Google says that calendar address doesn't exist. Copy the \"Secret address in iCal format\" "
                        "again (it may have been reset).")
            if exc.code in (401, 403):
                return "Google refused that address. Copy the \"Secret address in iCal format\" again."
            return f"Google Calendar answered with an error ({exc.code}). Try again in a minute."
        if isinstance(exc, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError)):
            return "Couldn't reach Google Calendar. Check your internet connection."
        if isinstance(exc, FileNotFoundError):
            return "That calendar file doesn't exist."
        if isinstance(exc, ValueError) or "ical" in name.lower():
            return ("That address didn't give back a calendar. Use the \"Secret address in iCal format\" "
                    "(it ends in .ics), not the public, embed or share link.")
    if isinstance(exc, PermissionError):
        return f"{OS_NAME} blocked access to a file (Dropbox or another app may have it open). It will retry."
    if isinstance(exc, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError)):
        return "Couldn't connect. Check your internet connection."
    if "cuda" in msg.lower() or "cudnn" in msg.lower() or "cublas" in msg.lower():
        return "The graphics card (CUDA) could not be used. See the log for details."
    first = msg.splitlines()[0] if msg else name
    return _short(first)


def report(log: logging.Logger, exc: BaseException, what: str = "", context: str = "") -> str:
    """Log the full error (with traceback) and return the short version for the screen."""
    log.warning("%s failed: %s", context or what or "Operation", exc, exc_info=exc)
    return friendly(exc, what)
