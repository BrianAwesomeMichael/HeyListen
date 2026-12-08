"""Audio sources. Each delivers mono float32 blocks at 16 kHz to a callback.

Audio is only held in memory long enough to transcribe it; nothing is written
to disk.
"""

from __future__ import annotations

import logging
import sys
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


def LoopbackSource(speaker: str = "", block_ms: int = 100):
    """What the computer is playing (the far side of a Teams/Zoom/Meet call).
    Windows: WASAPI loopback via `soundcard`. macOS: a Core Audio process tap
    (the heylisten-syscap helper, macOS 14.2+), or a virtual input device such as
    BlackHole when `system_device` names one."""
    if sys.platform == "darwin":
        if speaker.strip():
            src = MicSource(speaker, block_ms)
            src.name = "system"
            return src
        return MacTapSource(block_ms)
    return WasapiLoopbackSource(speaker, block_ms)


class WasapiLoopbackSource:
    """Windows: WASAPI loopback of the default (or chosen) speaker via `soundcard`."""

    name = "system"

    def __init__(self, speaker: str = "", block_ms: int = 100):
        self.speaker_spec = speaker
        self.block_ms = block_ms
        self.device_name = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _find_loopback(self):
        import soundcard as sc

        if self.speaker_spec:
            spk = next((s for s in sc.all_speakers() if self.speaker_spec.lower() in s.name.lower()), None)
            if spk is None:
                raise ValueError(f"No speaker matches {self.speaker_spec!r}. Try --list-devices.")
        else:
            spk = sc.default_speaker()
        return sc.get_microphone(id=str(spk.name), include_loopback=True)

    def start(self, on_audio: AudioCallback) -> None:
        loop_mic = self._find_loopback()
        self.device_name = f"system audio ({loop_mic.name})"
        rate = 48_000
        frames = int(rate * self.block_ms / 1000)
        ready = threading.Event()
        error: list[Exception] = []

        def run():
            import warnings
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.ole32.CoInitializeEx(None, 0)  # COM per thread for WASAPI
            warnings.filterwarnings("ignore", message="data discontinuity")
            try:
                with loop_mic.recorder(samplerate=rate, channels=1, blocksize=frames) as rec:
                    ready.set()
                    while not self._stop.is_set():
                        data = rec.record(numframes=frames)
                        mono = data.mean(axis=1) if data.ndim > 1 else data
                        on_audio(resample(mono.astype(np.float32), rate))
            except Exception as exc:
                error.append(exc)
                log.exception("System audio capture stopped")
                ready.set()

        self._thread = threading.Thread(target=run, name="loopback-source", daemon=True)
        self._thread.start()
        ready.wait(timeout=5)
        if error:
            raise error[0]

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)


def syscap_path() -> str | None:
    """The macOS system-audio helper: next to HeyListen.app's launcher, in the package
    (mac/build_syscap.sh puts it there), or HEYLISTEN_SYSCAP."""
    import os
    from pathlib import Path

    cands = [os.environ.get("HEYLISTEN_SYSCAP", ""),
             str(Path(__file__).resolve().parent.parent / "bin" / "heylisten-syscap")]
    return next((c for c in cands if c and os.access(c, os.X_OK)), None)


class MacTapSource:
    """macOS: everything the Mac plays, from the heylisten-syscap helper (a Core Audio
    process tap). The first time, macOS asks for "System Audio Recording" permission;
    without it the tap only delivers silence."""

    name = "system"

    def __init__(self, block_ms: int = 100):
        self.block_ms = block_ms
        self.device_name = "system audio (macOS)"
        self._proc = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self, on_audio: AudioCallback) -> None:
        import subprocess

        exe = syscap_path()
        if exe is None:
            raise RuntimeError("The system-audio helper isn't built. Run mac/build_syscap.sh, "
                               "or set system_device to a virtual device such as BlackHole.")
        self._stop.clear()
        self._proc = subprocess.Popen([exe], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)
        header = self._proc.stdout.readline().decode("ascii", "replace").split()
        if len(header) != 2 or header[0] != "HLCAP":
            err = self._proc.stderr.read().decode("utf-8", "replace").strip() if self._proc.poll() is not None else ""
            self.stop()
            raise RuntimeError(err or "The system-audio helper didn't start.")
        rate = int(header[1])
        frames = int(rate * self.block_ms / 1000)
        nbytes = frames * 4
        proc = self._proc

        def run():
            silent_since = time.monotonic()
            warned = False
            buf = b""
            try:
                while not self._stop.is_set():
                    chunk = proc.stdout.read(nbytes - len(buf))
                    if not chunk:
                        break
                    buf += chunk
                    if len(buf) < nbytes:
                        continue
                    block = np.frombuffer(buf, dtype="<f4")
                    buf = b""
                    if np.any(block):
                        silent_since = time.monotonic()
                    elif not warned and time.monotonic() - silent_since > 120:
                        warned = True   # no permission looks exactly like a quiet Mac
                        log.info("System audio has been silent for 2 minutes. If a call is playing, allow "
                                 "HeyListen in System Settings > Privacy & Security > Screen & System Audio Recording.")
                    on_audio(resample(block, rate))
            except Exception:
                log.exception("System audio capture stopped")
            if not self._stop.is_set():
                err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.poll() is not None else ""
                log.warning("System audio helper stopped%s", f": {err}" if err else "")

        self._thread = threading.Thread(target=run, name="syscap-source", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.stdin.close()      # the helper stops when its stdin closes
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                proc.kill()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None


def list_speakers() -> str:
    if sys.platform == "darwin":
        tap = syscap_path()
        return ("System audio (macOS): " + ("captured with a Core Audio tap (no setup needed)." if tap else
                "run mac/build_syscap.sh to capture it,") +
                "\nOr set [audio] system_device to a virtual input such as BlackHole (listed above).")
    import soundcard as sc

    default = sc.default_speaker().name
    return "Speakers / headsets for system audio (* = default):\n" + "\n".join(
        f"{'*' if s.name == default else ' '}      {s.name}" for s in sc.all_speakers())


class FileSource:
    """Plays a 16-bit PCM WAV into the pipeline at real-time speed. For testing
    and latency measurement without speaking into a mic."""

    name = "mic"

    def __init__(self, path: str, block_ms: int = 100, speed: float = 1.0, tail_silence_s: float = 2.0,
                 name: str = "mic"):
        self.name = name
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
