"""Screenshots and screen recordings you took during a meeting (Win+Shift+S,
PrtScn, Snipping Tool recordings; on a Mac ⌘⇧3/4/5) are copied next to the notes when it ends,
so they are kept with the meeting even if nobody shares the slides."""

from __future__ import annotations

import logging
import os
import shutil
import struct
import sys
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
VIDEOS = {".mp4", ".mkv", ".mov", ".webm"}
MAX_COPY_BYTES = 400 * 1024 * 1024       # bigger recordings are linked where they are, not copied
FOLDERID_SCREENSHOTS = "{B7BEDE81-DF94-4682-A7D8-57A52620B86F}"
FOLDERID_VIDEOS = "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}"


def _known_folder(guid: str) -> Path | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import uuid

        g = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
        buf = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(buf)) == 0:
            path = Path(buf.value)
            ctypes.windll.ole32.CoTaskMemFree(buf)
            return path
    except Exception:
        pass
    return None


def screenshot_folders(extra: list[str] | None = None) -> list[Path]:
    """Where Windows or macOS (and Dropbox / OneDrive) put screenshots and screen recordings."""
    home = Path.home()
    from ..macos import screenshot_folder
    cands = [_known_folder(FOLDERID_SCREENSHOTS), screenshot_folder()]
    videos = _known_folder(FOLDERID_VIDEOS)
    if videos:
        cands.append(videos / "Screen Recordings")
    cands += [home / "Pictures" / "Screenshots", home / "Videos" / "Screen Recordings"]
    if os.environ.get("OneDrive"):
        cands.append(Path(os.environ["OneDrive"]) / "Pictures" / "Screenshots")
    try:
        from ..config import dropbox_folder
        db = dropbox_folder()
        if db:
            cands.append(db / "Screenshots")
    except Exception:
        pass
    cands += [Path(os.path.expandvars(os.path.expanduser(e))) for e in (extra or []) if e]
    out: list[Path] = []
    for c in cands:
        if c is None:
            continue
        try:
            if c.is_dir() and not any(c.resolve() == o.resolve() for o in out):
                out.append(c)
        except OSError:
            continue
    return out


def find_shots(folders: list[Path], start: datetime, end: datetime) -> list[tuple[datetime, Path]]:
    """Images and recordings saved between start and end (newest folders first, no repeats)."""
    lo, hi = start.timestamp(), end.timestamp()
    found: dict[tuple[str, int], tuple[datetime, Path]] = {}
    for folder in folders:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            ext = os.path.splitext(e.name)[1].lower()
            if ext not in IMAGES | VIDEOS or not e.is_file():
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            if lo <= st.st_mtime <= hi:
                found.setdefault((e.name, st.st_size), (datetime.fromtimestamp(st.st_mtime), Path(e.path)))
    return sorted(found.values())


def png_size(path: Path) -> tuple[int, int] | None:
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", head[16:24])
    except OSError:
        pass
    return None


def is_video(rel: str) -> bool:
    return os.path.splitext(rel)[1].lower() in VIDEOS


def import_shots(notes, start: datetime, end: datetime, folders: list[Path]) -> int:
    """Copy screenshots taken during the meeting into the notes' files folder and list
    them in the notes. Skips ones already saved by HeyListen (same picture size within a
    few seconds: a Win+Shift+S both copies to the clipboard and saves a file)."""
    shots = find_shots(folders, start - timedelta(seconds=5), end + timedelta(seconds=30))
    if not shots:
        return 0
    have = []
    for when, rel in list(notes.shots):
        p = notes.folder / rel
        have.append((when, png_size(p), p.name))
    dest_dir = notes.files_dir
    added = 0
    for when, src in shots:
        size = png_size(src)
        if size and any(abs((when - w).total_seconds()) <= 8 and s == size for w, s, _ in have):
            continue
        name = f"{when:%H-%M-%S} {src.name}"
        if any(n == name for *_, n in have):
            continue
        try:
            big = src.stat().st_size > MAX_COPY_BYTES
            if big:
                target = src                       # a long recording stays where it is; the notes link to it
            else:
                dest_dir.mkdir(parents=True, exist_ok=True)
                target = dest_dir / name
                shutil.copy2(src, target)
        except OSError as exc:
            log.warning("Could not copy screenshot %s: %s", src, exc)
            continue
        notes.add_screenshot(when, target, external=True)
        have.append((when, size, name))
        added += 1
    log.info("Copied %d screenshot(s) / recording(s) from this meeting into the notes", added)
    return added
