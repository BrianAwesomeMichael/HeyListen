"""Audio sources. Each delivers mono float32 blocks at 16 kHz to a callback.

Audio is only held in memory long enough to transcribe it; nothing is written
to disk.
"""

from __future__ import annotations

import logging
import threading
import time
import wave
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
AudioCallback = Callable[[np.ndarray], None]


def resample(x: np.ndarray, src_rate: int, dst_rate: int = SAMPLE_RATE) -> np.ndarray:
    """Linear-interpolation resample; good enough for speech recognition."""
    if src_rate == dst_rate or len(x) == 0:
        return x.astype(np.float32, copy=False)
    n_out = int(round(len(x) * dst_rate / src_rate))
    t_out = np.linspace(0, len(x) - 1, n_out)
    return np.interp(t_out, np.arange(len(x)), x).astype(np.float32)


def list_devices() -> str:
    import sounddevice as sd

    lines = []
    default_in = sd.default.device[0]
    for i, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0:
            api = sd.query_hostapis(dev["hostapi"])["name"]
            mark = "*" if i == default_in else " "
            lines.append(f"{mark} {i:3d}  {dev['name']}  [{api}, {int(dev['default_samplerate'])} Hz]")
    return "Input devices (* = default):\n" + "\n".join(lines)


def _resolve_device(spec: str) -> int | None:
    """Device index from a number or part of a name; None means default."""
    import sounddevice as sd

    spec = (spec or "").strip()
    if not spec:
        return None
    if spec.isdigit():
        return int(spec)
    for i, dev in enumerate(sd.query_devices()):
        if dev["max_input_channels"] > 0 and spec.lower() in dev["name"].lower():
            return i
    raise ValueError(f"No input device matches {spec!r}. Try --list-devices.")


class MicSource:
    """Default (or chosen) microphone via PortAudio."""

    name = "mic"

    def __init__(self, device: str = "", block_ms: int = 100):
        self.device_spec = device
        self.block_ms = block_ms
        self._stream = None
        self.device_name = ""

    def start(self, on_audio: AudioCallback) -> None:
        import sounddevice as sd

        index = _resolve_device(self.device_spec)
        info = sd.query_devices(index, "input")
        self.device_name = info["name"]

        def open_stream(rate: int):
            def cb(indata, frames, time_info, status):
                if status:
                    log.debug("Audio status: %s", status)
                mono = indata[:, 0] if indata.ndim > 1 else indata
                on_audio(resample(mono.copy(), rate))

            return sd.InputStream(
                device=index, channels=1, samplerate=rate, dtype="float32",
                blocksize=int(rate * self.block_ms / 1000), callback=cb,
            )

        try:
            self._stream = open_stream(SAMPLE_RATE)
        except Exception:
            native = int(info["default_samplerate"])
            log.info("16 kHz not supported by %s; capturing at %d Hz", self.device_name, native)
            self._stream = open_stream(native)
        self._stream.start()

    def stop(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None


class FileSource:
    """Plays a 16-bit PCM WAV into the pipeline at real-time speed. For testing
    and latency measurement without speaking into a mic."""

    name = "mic"

    def __init__(self, path: str, block_ms: int = 100, speed: float = 1.0, tail_silence_s: float = 2.0):
        self.path = path
        self.block_ms = block_ms
        self.speed = speed
        self.tail_silence_s = tail_silence_s
        self.device_name = f"file: {path}"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.finished = threading.Event()

    def _load(self) -> np.ndarray:
        with wave.open(self.path, "rb") as w:
            if w.getsampwidth() != 2:
                raise ValueError("FileSource needs 16-bit PCM WAV")
            raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            audio = raw.reshape(-1, w.getnchannels()).mean(axis=1) / 32768.0
            return resample(audio.astype(np.float32), w.getframerate())

    def start(self, on_audio: AudioCallback) -> None:
        audio = np.concatenate([self._load(), np.zeros(int(SAMPLE_RATE * self.tail_silence_s), np.float32)])
        block = int(SAMPLE_RATE * self.block_ms / 1000)

        def run():
            t0 = time.monotonic()
            for n, i in enumerate(range(0, len(audio), block)):
                if self._stop.is_set():
                    break
                on_audio(audio[i:i + block])
                delay = t0 + (n + 1) * self.block_ms / 1000 / self.speed - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
            self.finished.set()

        self._thread = threading.Thread(target=run, name="file-source", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
