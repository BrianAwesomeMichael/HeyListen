"""Engine: wires audio sources to the transcriber and speaker tracker, and
publishes events.

Front ends call subscribe() and receive Caption / Status / SpeakerUpdate events
on a worker thread; they are responsible for moving them to their own UI thread.
"""

from __future__ import annotations

import dataclasses
import logging
import threading
from typing import Callable

import numpy as np

from ..config import Config
from .audio import FileSource, MicSource
from .events import Caption, Event, SpeakerUpdate, Status
from .naming import NameGuesser
from .transcriber import StreamingTranscriber

log = logging.getLogger(__name__)


class Engine:
    def __init__(self, config: Config, source: MicSource | FileSource | None = None):
        self.config = config
        self.source = source or MicSource(config.audio.mic_device)
        self._subscribers: list[Callable[[Event], None]] = []
        self.transcriber = StreamingTranscriber(config.stt, config.segmenter, self._on_transcript, self.source.name)
        self.speakers = None   # SpeakerTracker once loaded
        self.guesser = NameGuesser()
        self._running = False

    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subscribers.append(callback)

    def _publish(self, event: Event) -> None:
        for cb in list(self._subscribers):
            try:
                cb(event)
            except Exception:
                log.exception("Subscriber failed on %r", event)

    # ---- speakers ----------------------------------------------------------
    def _load_speakers(self) -> None:
        from .speakers import Embedder, SpeakerTracker, VoiceBook

        cfg = self.config.speakers
        data = self.config.data_path
        self._publish(Status("loading", "Loading voice model…"))
        embedder = Embedder(cfg.model, data / "models")
        voicebook = VoiceBook(data / "voices.json")
        self.speakers = SpeakerTracker(cfg, embedder, voicebook, self._on_speaker_update)
        self._refresh_hotwords()
        log.info("Speaker model loaded; %d saved voices in %s", len(voicebook.people), data)

    def _on_speaker_update(self, update: SpeakerUpdate) -> None:
        log.info("%s -> %s (%s, %s)", update.label, update.display, update.status, update.source)
        self._refresh_hotwords()
        self._publish(update)

    def _refresh_hotwords(self) -> None:
        if self.speakers is not None:
            self.transcriber.hotwords = " ".join(self.speakers.known_names())

    def rename_speaker(self, speaker_id: int, name: str | None) -> None:
        """The user named (or un-named) a voice. Safe to call from any thread."""
        if self.speakers is not None:
            self.speakers.set_name(speaker_id, name, "named", "you")

    def known_names(self) -> list[str]:
        return self.speakers.known_names() if self.speakers is not None else []

    def _on_transcript(self, event: Event, audio: np.ndarray | None) -> None:
        if isinstance(event, Caption) and self.speakers is not None and audio is not None and event.text:
            try:
                sid = self.speakers.identify(audio, commit=event.final)
                event = dataclasses.replace(event, speaker_id=sid)
                if event.final and self.config.speakers.auto_name:
                    for g in self.guesser.observe(sid, event.text, event.end_s, self.speakers.name_of(sid)):
                        log.info("Name guess: Speaker %s is %s (%s)", g.speaker_id, g.name, g.reason)
                        self.speakers.apply_guess(g.speaker_id, g.name, g.confirmed)
            except Exception:
                log.exception("Speaker identification failed")
        self._publish(event)

    # ---- lifecycle -----------------------------------------------------------
    def start(self) -> None:
        """Load the models and start listening. Blocks until listening."""
        try:
            if self.config.speakers.enabled:
                try:
                    self._load_speakers()
                except Exception:
                    log.exception("Speaker identification unavailable; captions continue without names")
            self.transcriber.load()
            self.transcriber.start()
            self.source.start(self.transcriber.feed)
            self._running = True
            self._publish(Status(
                "listening", f"Input: {self.source.device_name}",
                device=self.transcriber.device_desc, model=self.transcriber.model_name,
            ))
        except Exception as exc:
            log.exception("Engine failed to start")
            self._publish(Status("error", str(exc)))
            self.stop()

    def start_async(self) -> threading.Thread:
        t = threading.Thread(target=self.start, name="engine-start", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        self.source.stop()
        self.transcriber.stop()
        if self.speakers is not None:
            try:
                self.speakers.finish_session()
            except Exception:
                log.exception("Could not save voiceprints")
        if self._running:
            self._running = False
            self._publish(Status("stopped", "Not listening"))
