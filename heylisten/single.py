"""Only one HeyListen at a time.

The first copy holds a named lock (a Windows mutex) and listens on a local
socket. A second launch finds the lock, sends its request ("show", "listen",
"settings") to the first copy, and exits.
"""

from __future__ import annotations

import getpass
import logging
import re
import sys
import time

log = logging.getLogger(__name__)


def _name() -> str:
    try:
        user = getpass.getuser()
    except Exception:
        user = "user"
    return "HeyListen-" + re.sub(r"[^A-Za-z0-9_-]", "_", user)


class SingleInstance:
    def __init__(self, name: str | None = None):
        self.name = name or _name()
        self._mutex = None
        self.server = None

    def acquire(self) -> bool:
        """True if this is the only copy running (keep the object alive while running)."""
        if sys.platform == "win32":
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            self._mutex = kernel32.CreateMutexW(None, False, f"Local\\{self.name}")
            return ctypes.get_last_error() != 183   # ERROR_ALREADY_EXISTS
        # Elsewhere: a lock file.
        import fcntl
        import tempfile

        self._mutex = open(f"{tempfile.gettempdir()}/{self.name}.lock", "w")
        try:
            fcntl.flock(self._mutex, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def listen(self, on_message) -> None:
        """Call on_message(text) in the Qt thread when another launch sends a request."""
        from PySide6.QtNetwork import QLocalServer

        self.server = QLocalServer()
        QLocalServer.removeServer(self.name)
        if not self.server.listen(self.name):
            log.warning("Single-instance socket unavailable: %s", self.server.errorString())
            return

        def on_connection():
            sock = self.server.nextPendingConnection()
            if sock is None:
                return

            def read():
                data = bytes(sock.readAll()).decode("utf-8", "replace").strip()
                if data:
                    for msg in data.splitlines():
                        on_message(msg.strip())
                sock.disconnectFromServer()

            sock.readyRead.connect(read)

        self.server.newConnection.connect(on_connection)

    def send(self, message: str, wait_s: float = 5.0) -> bool:
        """Send a request to the running copy. It may still be starting, so retry for a bit."""
        from PySide6.QtNetwork import QLocalSocket

        deadline = time.monotonic() + wait_s
        while True:
            sock = QLocalSocket()
            sock.connectToServer(self.name)
            if sock.waitForConnected(500):
                sock.write((message + "\n").encode("utf-8"))
                sock.flush()
                sock.waitForBytesWritten(1000)
                sock.disconnectFromServer()
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.3)
