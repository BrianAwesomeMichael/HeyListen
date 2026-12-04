"""Optional: keep the audio of a meeting, for testing and tuning only.

Off by default (raw audio is never kept unless you turn this on for a meeting).
Writes one 16 kHz mono WAV per source to <data folder>/recordings/<meeting>/,
padded with silence where a source delivered nothing (call audio goes quiet
between lines), so mic.wav and system.wav stay in step and can be replayed with
--file mic.wav --system-file system.wav.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import wave
from datetime import datetime
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)
SR = 16_000


class SourceRecorder:
    def __init__(self, path: Path, started: float):
        self.path = path
        self.started = started
        self.samples = 0
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self._wav = wave.open(str(path), "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)
        self._wav.setframerate(SR)

    def write(self, block: np.ndarray) -> None:
        with self._lock:
            if self._wav is None:
                return
            behind = int((time.monotonic() - self.started) * SR) - self.samples - len(block)
            if behind > SR // 5:          # the source was silent: pad so files stay aligned
                self._wav.writeframes(np.zeros(behind, np.int16).tobytes())
                self.samples += behind
            pcm = (np.clip(block, -1.0, 1.0) * 32767).astype(np.int16)
            self._wav.writeframes(pcm.tobytes())
            self.samples += len(block)

    def close(self) -> None:
        with self._lock:
            if self._wav is not None:
                self._wav.close()
                self._wav = None


class MeetingRecorder:
    def __init__(self, root: Path, title: str):
        stamp = f"{datetime.now():%Y-%m-%d %H-%M} {title}"
        self.folder = root / re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", stamp).strip()
        self.started = time.monotonic()
        self.sources: dict[str, SourceRecorder] = {}

    def write(self, name: str, block: np.ndarray) -> None:
        rec = self.sources.get(name)
        if rec is None:
            rec = self.sources.setdefault(name, SourceRecorder(self.folder / f"{name}.wav", self.started))
        try:
            rec.write(block)
        except Exception:
            log.exception("Recording %s failed", name)

    def close(self) -> None:
        for r in self.sources.values():
            r.close()
        if self.sources:
            log.info("Meeting audio saved in %s", self.folder)
