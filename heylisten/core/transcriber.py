"""Streaming speech-to-text: Silero VAD endpointing + faster-whisper.

Audio arrives in small blocks. The pending utterance is re-transcribed every
`partial_interval_s` (partial captions) and finalized once `end_silence_s` of
silence follows speech, or when it reaches `max_utterance_s`.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from pathlib import Path
import itertools
from typing import Callable, Iterator, NamedTuple

import numpy as np

from ..config import SegmenterConfig, SttConfig
from .audio import SAMPLE_RATE
from .events import Caption, Event, Status

log = logging.getLogger(__name__)

SR = SAMPLE_RATE
LEAD_IN_S = 0.3      # audio kept before detected speech so first words are not clipped
TAIL_PAD_S = 0.2     # audio kept after the last speech when finalizing
VAD_EVERY_S = 0.2
MIN_PARTIAL_S = 1.0  # no partial captions until this much audio is pending


def add_cuda_dll_dirs() -> None:
    """Make pip-installed CUDA libraries (nvidia-cublas-cu12, nvidia-cudnn-cu12)
    visible to CTranslate2 on Windows."""
    if os.name != "nt":
        return
    try:
        import nvidia  # namespace package from the nvidia-* wheels
    except ImportError:
        return
    for base in nvidia.__path__:
        for bin_dir in Path(base).glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


def find_endpoint(
    pending_len: int,
    speech: list[dict],
    end_silence_s: float,
    max_utterance_s: float,
    sr: int = SR,
) -> int | None:
    """Where to cut the pending buffer to finalize an utterance, or None to keep
    listening. `speech` is Silero output: [{"start": i, "end": j}, ...] in samples."""
    if not speech:
        return None
    last_end = speech[-1]["end"]
    if pending_len - last_end >= end_silence_s * sr:
        return min(pending_len, last_end + int(TAIL_PAD_S * sr))
    if pending_len >= max_utterance_s * sr:
        # Cut in the longest gap inside the utterance if there is one, else at the end.
        gaps = [(b["start"] - a["end"], (a["end"] + b["start"]) // 2) for a, b in zip(speech, speech[1:])]
        if gaps:
            gap, mid = max(gaps)
            if gap >= 0.15 * sr:
                return mid
        return pending_len
    return None


class Word(NamedTuple):
    text: str
    start: float  # seconds from the start of the transcribed audio
    end: float


# Words ending in "." that do not end a sentence.
ABBREVIATIONS = {"dr.", "mr.", "mrs.", "ms.", "st.", "vs.", "e.g.", "i.e.", "etc.", "approx.", "no.", "jr.", "sr."}


def last_sentence_end(words: list[Word]) -> int | None:
    """Index of the last word that ends a complete sentence, as long as more
    words follow it (so the sentence is clearly finished). None if there is none."""
    for i in range(len(words) - 2, -1, -1):
        w = words[i].text.rstrip('"\')]Â»â€â€™')
        if w.endswith(("?", "!")) or (w.endswith(".") and w.lower() not in ABBREVIATIONS and not w.endswith("..")):
            return i
    return None


def mlx_available() -> bool:
    """Apple Silicon with mlx-whisper installed (pip install -e ".[mac]")."""
    import platform
    import sys

    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    import importlib.util
    return importlib.util.find_spec("mlx_whisper") is not None


class _Segment(NamedTuple):
    text: str
    no_speech_prob: float
    words: list


class _Info(NamedTuple):
    language: str | None


class _MlxWord(NamedTuple):   # faster-whisper's word shape
    word: str
    start: float
    end: float


class MlxWhisper:
    """Whisper on the Apple Silicon GPU (mlx-whisper), with the same transcribe() shape as
    faster-whisper's WhisperModel. Every call runs on one thread of its own: MLX streams
    belong to a thread, and the mic and system audio take turns on the one GPU anyway."""

    _pool = None   # one thread for every MLX model: they share the GPU and MLX streams belong to a thread

    def __init__(self, repo: str):
        from concurrent.futures import ThreadPoolExecutor

        self.repo = repo
        if MlxWhisper._pool is None:
            MlxWhisper._pool = ThreadPoolExecutor(1, thread_name_prefix="mlx-whisper")

    def _run(self, audio, language, word_timestamps, initial_prompt):
        import mlx_whisper

        return mlx_whisper.transcribe(
            audio, path_or_hf_repo=self.repo, language=language, word_timestamps=word_timestamps,
            condition_on_previous_text=False, initial_prompt=initial_prompt or None,
            temperature=0.0, verbose=None)

    def transcribe(self, audio, language=None, word_timestamps=False, hotwords=None, **_ignored):
        result = self._pool.submit(self._run, audio.astype(np.float32, copy=False), language,
                                   word_timestamps, hotwords).result()
        segments = [
            _Segment(seg.get("text", ""), float(seg.get("no_speech_prob", 0.0)),
                     [_MlxWord(w["word"], float(w["start"]), float(w["end"])) for w in seg.get("words") or []])
            for seg in result.get("segments", [])
        ]
        return segments, _Info(result.get("language"))


class WhisperRunner:
    """One Whisper model shared by every audio source (mic, system audio)."""

    def __init__(self, stt: SttConfig):
        self.stt = stt
        self.model = None
        self.device_desc = ""
        self.model_name = ""
        self.hotwords = ""   # names Whisper should prefer, e.g. "Jaymi Dr. Patel"
        self.live_model = None   # optional small model for the words shown while someone talks (Mac: base.en)
        self._load_lock = threading.Lock()

    def load(self, emit_status: Callable[[Status], None]) -> None:
        with self._load_lock:        # the reminder may be loading it already: wait for that
            self._load(emit_status)

    def _load(self, emit_status: Callable[[Status], None]) -> None:
        if self.model is not None:   # already loaded (the tray app reuses one model across meetings)
            return
        want = self.stt.device
        if want == "mlx" or (want == "auto" and mlx_available()):
            short = self.stt.mlx_model.rsplit("/", 1)[-1]
            emit_status(Status("loading", f"Loading {short} on the GPU (MLX)…"))
            try:
                model = MlxWhisper(self.stt.mlx_model)
                list(model.transcribe(np.zeros(SR, np.float32), language="en")[0])   # downloads + warms up
                live = None
                live_repo = self.stt.mlx_live_model
                if live_repo and ".en" in live_repo.rsplit("/", 1)[-1] and self.stt.language not in ("", "en"):
                    live_repo = ""   # an English-only model can't show other languages
                if live_repo and live_repo != self.stt.mlx_model:
                    emit_status(Status("loading", "Loading the live-captions model…"))
                    try:
                        live = MlxWhisper(live_repo)
                        list(live.transcribe(np.zeros(SR, np.float32), language="en", word_timestamps=True)[0])
                    except Exception as exc:
                        log.warning("Live-captions model %s unavailable, using %s for everything: %s",
                                    live_repo, short, exc)
                        live = None
                self.model, self.live_model, self.device_desc, self.model_name = model, live, "mlx gpu", short
                log.info("Whisper %s loaded on the Apple GPU (MLX)%s", self.stt.mlx_model,
                         f", live captions with {live_repo}" if live else "")
                return
            except Exception as exc:
                if want == "mlx":
                    raise RuntimeError(f"Could not load Whisper with MLX: {exc}") from exc
                log.warning("Could not load %s with MLX, using faster-whisper on the CPU: %s",
                            self.stt.mlx_model, exc)

        add_cuda_dll_dirs()
        import ctranslate2
        from faster_whisper import WhisperModel

        use_cuda = want == "cuda" or (want == "auto" and ctranslate2.get_cuda_device_count() > 0)
        attempts = []
        if use_cuda:
            ct = "float16" if self.stt.compute_type == "auto" else self.stt.compute_type
            attempts.append(("cuda", ct, self.stt.model))
        if want != "cuda":
            ct = "int8" if self.stt.compute_type == "auto" or use_cuda else self.stt.compute_type
            attempts.append(("cpu", ct, self.stt.cpu_model or self.stt.model))

        last_err: Exception | None = None
        for device, compute_type, model_name in attempts:
            emit_status(Status("loading", f"Loading {model_name} on {device}…"))
            try:
                # Two workers so mic and system audio can transcribe at the same time.
                model = WhisperModel(model_name, device=device, compute_type=compute_type, num_workers=2)
                # Warm up so the first real caption is not slowed by kernel setup.
                list(model.transcribe(np.zeros(SR, np.float32), beam_size=1, language="en")[0])
                self.model = model
                self.device_desc = f"{device} {compute_type}"
                self.model_name = model_name
                log.info("Whisper %s loaded on %s", model_name, self.device_desc)
                return
            except Exception as exc:  # fall through to the next option
                log.warning("Could not load %s on %s: %s", model_name, device, exc)
                last_err = exc
        raise RuntimeError(f"Could not load a Whisper model: {last_err}")

    def transcribe(self, audio: np.ndarray, with_words: bool = False, live: bool = False
                   ) -> tuple[str, str | None, float, list[Word]]:
        """live: for the words shown while someone is still talking; uses the small live model
        when there is one. Finished lines always use the main model."""
        t0 = time.perf_counter()
        model = self.live_model if live and self.live_model is not None else self.model
        segments, info = model.transcribe(
            audio,
            language=self.stt.language or None,
            beam_size=self.stt.beam_size,
            condition_on_previous_text=False,
            without_timestamps=not with_words,
            word_timestamps=with_words,
            hotwords=self.hotwords or None,
            vad_filter=False,  # endpointing already ran Silero on this audio
        )
        kept = [s for s in segments if s.no_speech_prob < 0.8]
        text = " ".join(s.text.strip() for s in kept).strip()
        words = [Word(w.word.strip(), w.start, w.end) for s in kept for w in (s.words or []) if w.word.strip()]
        return text, info.language, (time.perf_counter() - t0) * 1000, words


class StreamingTranscriber:
    """Turns one audio source into captions."""

    def __init__(self, runner: WhisperRunner, seg: SegmenterConfig,
                 emit: Callable[[Event, np.ndarray | None], None], source: str = "mic",
                 ids: Iterator[int] | None = None):
        """emit(event, audio) gets the audio of each caption too, so the engine
        can work out who said it. The audio is not kept. `ids` is shared by all
        transcribers so caption ids are unique across sources."""
        self.runner = runner
        self.seg = seg
        self.emit = emit
        self.source = source
        self.ids = ids or itertools.count(1)
        self._q: queue.Queue[np.ndarray] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _transcribe(self, audio: np.ndarray, with_words: bool = False, live: bool = False):
        if live:
            return self.runner.transcribe(audio, with_words, live=True)
        return self.runner.transcribe(audio, with_words)

    @property
    def _two_models(self) -> bool:
        return getattr(self.runner, "live_model", None) is not None

    # ---- streaming loop -------------------------------------------------
    def feed(self, block: np.ndarray) -> None:
        """Called from the audio thread."""
        self._q.put(block)

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"transcriber-{self.source}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        vad_opts = VadOptions(min_silence_duration_ms=int(self.seg.end_silence_s * 500), speech_pad_ms=60)
        pending = np.zeros(0, np.float32)
        pending_start = 0          # session sample index of pending[0]
        session_samples = 0
        next_id = next(self.ids)
        last_partial = 0.0
        last_partial_len = 0
        last_vad = 0.0
        last_audio = time.monotonic()
        prev_sentence: str | None = None

        while not self._stop.is_set():
            try:
                blocks = [self._q.get(timeout=0.05)]
                last_audio = time.monotonic()
            except queue.Empty:
                gap = time.monotonic() - last_audio
                if len(pending) <= int(LEAD_IN_S * SR) or gap < 0.25:
                    continue
                # The source went quiet mid-utterance (system audio delivers nothing
                # during silence): count the gap as silence so the line can end.
                blocks = [np.zeros(int(gap * SR), np.float32)]
                last_audio = time.monotonic()
            while not self._q.empty():
                blocks.append(self._q.get_nowait())
            new = np.concatenate(blocks)
            pending = np.concatenate([pending, new])
            session_samples += len(new)

            now = time.monotonic()
            if now - last_vad < VAD_EVERY_S:
                continue
            last_vad = now

            speech = get_speech_timestamps(pending, vad_opts)
            if not speech:
                # Nothing said yet: keep a short lead-in only.
                keep = int(LEAD_IN_S * SR)
                if len(pending) > keep:
                    pending_start += len(pending) - keep
                    pending = pending[-keep:]
                continue

            # Drop silence before the first speech (keeping a lead-in).
            trim = max(0, speech[0]["start"] - int(LEAD_IN_S * SR))
            if trim:
                pending = pending[trim:]
                pending_start += trim
                speech = [{"start": s["start"] - trim, "end": s["end"] - trim} for s in speech]

            cut = find_endpoint(len(pending), speech, self.seg.end_silence_s, self.seg.max_utterance_s)
            if cut is not None:
                audio = pending[:cut]
                # Wall-clock time when the last speech sample was captured.
                speech_end_wall = now - (len(pending) - min(speech[-1]["end"], cut)) / SR
                text, lang, compute, _ = self._transcribe(audio)
                # An empty final still goes out if a partial was shown, so the UI can remove it.
                if text or last_partial_len:
                    self.emit(Caption(
                        id=next_id, text=text, final=True, source=self.source,
                        start_s=pending_start / SR, end_s=(pending_start + cut) / SR,
                        language=lang, compute_ms=compute,
                        latency_ms=(time.monotonic() - speech_end_wall) * 1000,
                    ), audio)
                    next_id = next(self.ids)
                pending = pending[cut:]
                pending_start += cut
                last_partial_len = 0
                prev_sentence = None
                continue

            # Re-transcribe the utterance in progress: for live captions, and to
            # find finished sentences when the speaker does not pause.
            if not (self.seg.live_partials or self.seg.split_sentences):
                continue
            grew = len(pending) - last_partial_len >= int((0.2 if self._two_models else 0.3) * SR)
            long_enough = len(pending) >= int(MIN_PARTIAL_S * SR)  # tiny clips make Whisper guess
            # With a small live model a pass takes ~0.15 s, so the live words can update twice as often.
            interval = min(self.seg.partial_interval_s, 0.25) if self._two_models else self.seg.partial_interval_s
            if not (now - last_partial >= interval and grew and long_enough):
                continue
            text, lang, compute, words = self._transcribe(pending, with_words=self.seg.split_sentences, live=True)
            last_partial = time.monotonic()
            last_partial_len = len(pending)

            if self.seg.split_sentences:
                b = last_sentence_end(words)
                sentence = " ".join(w.text for w in words[: b + 1]) if b is not None else None
                # Only split once two passes in a row agree on the sentence; a single
                # pass may still change its mind about the last words.
                if sentence and sentence == prev_sentence:
                    gap_mid = (words[b].end + words[b + 1].start) / 2
                    cut = min(len(pending), max(1, int(gap_mid * SR)))
                    if self._two_models:   # the live model found the break; the main model writes the line
                        final_text, lang, compute, _ = self._transcribe(pending[:cut])
                        sentence = final_text or sentence
                    self.emit(Caption(
                        id=next_id, text=sentence, final=True, source=self.source,
                        start_s=pending_start / SR, end_s=(pending_start + cut) / SR,
                        language=lang, compute_ms=compute,
                        latency_ms=(time.monotonic() - (now - (len(pending) - int(words[b].end * SR)) / SR)) * 1000,
                    ), pending[:cut])
                    next_id = next(self.ids)
                    pending = pending[cut:]
                    pending_start += cut
                    prev_sentence = None
                    if self.seg.live_partials:
                        rest = " ".join(w.text for w in words[b + 1:])
                        self.emit(Caption(
                            id=next_id, text=rest, final=False, source=self.source,
                            start_s=pending_start / SR, end_s=(pending_start + len(pending)) / SR,
                            language=lang, compute_ms=compute,
                        ), pending)
                        last_partial_len = len(pending)
                    else:
                        last_partial_len = 0
                    continue
                prev_sentence = sentence

            if self.seg.live_partials and text:
                self.emit(Caption(
                    id=next_id, text=text, final=False, source=self.source,
                    start_s=pending_start / SR, end_s=(pending_start + len(pending)) / SR,
                    language=lang, compute_ms=compute,
                ), pending)
