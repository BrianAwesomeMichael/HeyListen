"""Engine: wires audio sources -> transcribers -> speakers / terms / notes /
suggestions, and publishes events.

Front ends call subscribe() and receive events on worker threads; they are
responsible for moving them to their own UI thread. Nothing here imports a UI.
"""

from __future__ import annotations

import dataclasses
import difflib
import itertools
import logging
import re
import threading
import time
from collections import deque
from datetime import datetime
from typing import Callable

import numpy as np

from ..config import Config
from .audio import LoopbackSource, MicSource
from .events import Caption, Event, Notice, SpeakerUpdate, Status
from .knowledge import Knowledge, reference_folders
from .llm import Claude
from .meeting import Meeting
from .naming import NameGuesser
from .notes import NotesWriter
from .people import PeopleBook, resolve_name
from .redact import Redactor
from .suggest import Suggester
from .transcriber import StreamingTranscriber, WhisperRunner

log = logging.getLogger(__name__)

ECHO_WINDOW_S = 8.0
ECHO_SIMILARITY = 0.6


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()


def build_sources(config: Config) -> list:
    out = []
    for name in config.audio.sources:
        if name == "mic":
            out.append(MicSource(config.audio.mic_device))
        elif name == "system":
            out.append(LoopbackSource(config.audio.system_device))
        else:
            log.warning("Unknown audio source %r ignored (use mic, system)", name)
    return out


class Engine:
    def __init__(self, config: Config, sources: list | None = None, notes_title: str = "",
                 meeting: Meeting | None = None, runner: WhisperRunner | None = None,
                 people: PeopleBook | None = None):
        """meeting: the calendar event this session belongs to (title, client, agenda,
        attendees). runner: a Whisper model already loaded by the tray app."""
        self.config = config
        self.meeting = meeting
        self.people = people if people is not None else PeopleBook(config.data_path / "people.json")
        if meeting is not None:
            self.people.add_meeting(meeting)
        self.sources = sources if sources is not None else build_sources(config)
        self._subscribers: list[Callable[[Event], None]] = []
        self.runner = runner or WhisperRunner(config.stt)
        ids = itertools.count(1)
        self.transcribers = [StreamingTranscriber(self.runner, config.segmenter, self._on_transcript, s.name, ids)
                             for s in self.sources]
        self.active_sources: list = []
        self.speakers = None   # SpeakerTracker once loaded
        self.guesser = NameGuesser()
        self.terms = None      # TermsService once loaded
        self.claude = Claude(config.cloud)
        self.redactor = Redactor()
        self.suggester = Suggester(config.suggestions, self.claude, self._publish, self.redactor)
        self.suggester.meeting = meeting
        self.client = meeting.client if meeting else "Unsorted"
        self.knowledge: Knowledge | None = None
        if config.knowledge.enabled:
            self.knowledge = Knowledge(reference_folders(config.notes_path, self.client, config.knowledge.folder_name))
            self.suggester.knowledge = self.knowledge
            self.suggester.knowledge_chars = config.knowledge.max_chars
        self.notes: NotesWriter | None = None
        self.notes_title = notes_title or (meeting.title if meeting else "") or config.notes.title
        self._final_lock = threading.Lock()
        self._recent: deque[tuple[float, str, int, str]] = deque(maxlen=40)  # (t, source, id, norm text)
        self._running = False
        self.started_at: datetime | None = None
        # Every finished line, for the end-of-meeting review: id -> (start_s, end_s, speaker_id, source, text)
        self.transcript: dict[int, tuple[float, float, int | None, str, str]] = {}
        self.subscribe(self._record)

    def _record(self, ev: Event) -> None:
        if isinstance(ev, Caption) and ev.final:
            if ev.text:
                self.transcript[ev.id] = (ev.start_s, ev.end_s, ev.speaker_id, ev.source, ev.text)
            else:
                self.transcript.pop(ev.id, None)   # retracted echo or noise

    # ---- end-of-meeting review ---------------------------------------------------------
    def voices(self) -> list[tuple[str, float, float]]:
        """(display name, seconds talking, seconds of that on the mic), most talkative first."""
        totals: dict[str, list[float]] = {}
        for start, end, sid, source, _ in list(self.transcript.values()):
            t = totals.setdefault(self.speaker_display(sid, source), [0.0, 0.0])
            t[0] += max(0.0, end - start)
            if source == "mic":
                t[1] += max(0.0, end - start)
        return sorted(((k, v[0], v[1]) for k, v in totals.items()), key=lambda x: -x[1])

    def guess_me(self) -> str | None:
        """Which voice is you: the one named like [suggestions] my_name, or on a call
        (meeting audio heard too) the voice that talked most into the mic."""
        voices = self.voices()
        me = self.config.suggestions.my_name.strip().lower()
        if me:
            for name, _, _ in voices:
                if name.lower().split()[0] == me.split()[0]:
                    return name
        heard_call = any(src == "system" for *_, src, _ in self.transcript.values())
        on_mic = [v for v in voices if v[2] > 0]
        if heard_call and on_mic:
            return max(on_mic, key=lambda v: v[2])[0]
        return None

    def review_lines(self, me: str):
        from .coach import TLine

        return [TLine(start, end, self.speaker_display(sid, source), text,
                      self.speaker_display(sid, source) == me, source)
                for start, end, sid, source, text in sorted(self.transcript.values(), key=lambda t: t[0])]

    # ---- events ---------------------------------------------------------------
    def subscribe(self, callback: Callable[[Event], None]) -> None:
        self._subscribers.append(callback)

    def _publish(self, event: Event) -> None:
        for cb in list(self._subscribers):
            try:
                cb(event)
            except Exception:
                log.exception("Subscriber failed on %r", event)

    # ---- speakers ---------------------------------------------------------------
    def _load_speakers(self) -> None:
        from .speakers import Embedder, SpeakerTracker, VoiceBook

        cfg = self.config.speakers
        data = self.config.data_path
        self._publish(Status("loading", "Loading voice model…"))
        embedder = Embedder(cfg.model, data / "models")
        voicebook = VoiceBook(data / "voices.json")
        self.speakers = SpeakerTracker(cfg, embedder, voicebook, self._on_speaker_update)
        self.speakers.resolve = self.resolve
        self._refresh_names()
        log.info("Speaker model loaded; %d saved voices in %s", len(voicebook.people), data)

    def _on_speaker_update(self, update: SpeakerUpdate) -> None:
        log.info("%s -> %s (%s, %s)", update.label, update.display, update.status, update.source)
        if update.status == "named" and update.name:
            try:
                self.people.remember_name(update.name)
            except Exception:
                log.exception("Could not update people.json")
        self._refresh_names()
        self._publish(update)

    def _refresh_names(self) -> None:
        voices = self.speakers.known_names() if self.speakers is not None else []
        attendees = self.meeting.names() if self.meeting else []
        # Whisper hints: today's attendees (first and full names) and known voices.
        hints = list(dict.fromkeys([n.split()[0] for n in attendees] + attendees + voices))
        self.runner.hotwords = " ".join(hints)[:400]
        self.suggester.names = set(attendees) | set(voices) | {n.split()[0] for n in attendees}

    def rename_speaker(self, speaker_id: int, name: str | None) -> None:
        """The user named (or un-named) a voice. Safe to call from any thread."""
        if self.speakers is not None:
            self.speakers.set_name(speaker_id, name, "named", "you")

    def resolve(self, heard: str) -> str:
        """A heard first name -> the full name of a matching attendee or known person."""
        return resolve_name(heard, self.meeting.attendees if self.meeting else [], self.people)

    def known_names(self) -> list[str]:
        """Names to offer when naming a voice: today's attendees first, then known voices, then everyone else."""
        names = []
        if self.meeting:
            names += [p.name for p in self.meeting.external] + [p.name for p in self.meeting.internal]
        if self.speakers is not None:
            names += self.speakers.known_names()
        names += self.people.names(self.client)[:40]
        return list(dict.fromkeys(n for n in names if n))

    def speaker_display(self, speaker_id: int | None, source: str) -> str:
        if self.speakers is not None and speaker_id is not None:
            sp = self.speakers.speakers.get(speaker_id)
            if sp is not None:
                return sp.update_event().display
        return {"mic": "Room", "system": "Meeting"}.get(source, source)

    def is_me(self, speaker_id: int | None) -> bool:
        me = self.config.suggestions.my_name.strip().lower()
        if not me or self.speakers is None:
            return False
        name = self.speakers.name_of(speaker_id)
        return bool(name) and name.lower().split()[0] == me.split()[0]

    # ---- terms and suggestions (UI calls these) ----------------------------------------
    def set_term_known(self, key: str, known: bool) -> None:
        if self.terms is not None:
            self.terms.set_known(key, known)

    def look_up(self, word: str) -> None:
        if self.terms is not None:
            self.terms.look_up(word)

    def suggest(self, mode: str = "reply", reason: str = "Asked by you") -> None:
        self.suggester.request(mode, reason)

    def cloud_status(self) -> tuple[bool, str]:
        return self.claude.available()

    # ---- transcript pipeline ---------------------------------------------------------
    def _is_echo(self, cap: Caption) -> bool:
        """With speakers (not headphones), the mic hears the meeting audio too.
        Keep the clean system-audio copy and drop/retract the mic copy."""
        if not self.config.audio.drop_echo or len(self.active_sources) < 2:
            return False
        now, norm = time.monotonic(), _norm(cap.text)
        for t, source, cid, other in list(self._recent):
            if now - t > ECHO_WINDOW_S or source == cap.source or not other or not norm:
                continue
            if difflib.SequenceMatcher(None, norm, other).ratio() >= ECHO_SIMILARITY:
                if cap.source == "mic":
                    return True
                # The system copy arrived second: retract the earlier mic line.
                self._recent.remove((t, source, cid, other))
                self._publish(Caption(id=cid, text="", final=True, source=source, start_s=0, end_s=0))
        self._recent.append((now, cap.source, cap.id, norm))
        return False

    def _on_transcript(self, event: Event, audio: np.ndarray | None) -> None:
        if not isinstance(event, Caption):
            self._publish(event)
            return
        if not event.final:
            if self.speakers is not None and audio is not None and event.text:
                try:
                    event = dataclasses.replace(event, speaker_id=self.speakers.identify(audio, commit=False))
                except Exception:
                    log.exception("Speaker peek failed")
            self._publish(event)
            return

        with self._final_lock:   # finals from mic and system are processed one at a time
            if event.text and self._is_echo(event):
                log.info("Dropped mic echo of meeting audio: %s", event.text)
                event = dataclasses.replace(event, text="")
            if event.text and self.speakers is not None and audio is not None:
                try:
                    sid = self.speakers.identify(audio, commit=True)
                    event = dataclasses.replace(event, speaker_id=sid)
                    if self.config.speakers.auto_name:
                        for g in self.guesser.observe(sid, event.text, event.end_s, self.speakers.name_of(sid)):
                            full = self.resolve(g.name)
                            log.info("Name guess: Speaker %s is %s (%s)", g.speaker_id, full, g.reason)
                            self.speakers.apply_guess(g.speaker_id, full, g.confirmed)
                except Exception:
                    log.exception("Speaker identification failed")
            if event.text and self.terms is not None:
                try:
                    event = dataclasses.replace(event, terms=self.terms.scan(event.text, self.known_names()))
                except Exception:
                    log.exception("Term scan failed")
            self._publish(event)
            if event.text:
                who = self.speaker_display(event.speaker_id, event.source)
                self.suggester.on_final(who, event.text, self.is_me(event.speaker_id))

    # ---- lifecycle -------------------------------------------------------------------
    def start(self) -> None:
        """Load the models and start listening. Blocks until listening."""
        try:
            if self.config.notes.enabled:
                self.notes = NotesWriter(self.config.notes_path / self.client, self.notes_title, datetime.now(),
                                         meeting=self.meeting)
                self.subscribe(self.notes)
                self._publish(Notice("notes", f"Notes auto-save to {self.notes.path}", str(self.notes.path)))
            if self.config.terms.enabled:
                from .terms import DefinitionLookup, Glossary, TermsService

                glossary = Glossary(self.config.data_path / "glossary.json")
                lookup = DefinitionLookup(self.config.terms, self.config.cloud, self.claude)
                self.terms = TermsService(self.config.terms, glossary, lookup, self._publish)
                self.redactor.keep = {e.term.lower() for e in glossary.entries.values()}
                log.info("Glossary: %d terms; definitions via %s", len(glossary.entries),
                         ", ".join(["glossary"] + lookup.providers()))
            ok, why = self.claude.available()
            self._publish(Notice("cloud", why if ok else f"Claude off: {why}", "on" if ok else "off"))
            if self.config.speakers.enabled:
                try:
                    self._load_speakers()
                except Exception:
                    log.exception("Speaker identification unavailable; captions continue without names")
            self.runner.load(self._publish)
            if self.notes is not None:
                self.notes.started = datetime.now()   # caption times count from here
            for src, tr in zip(self.sources, self.transcribers):
                try:
                    tr.start()
                    src.start(tr.feed)
                    self.active_sources.append(src)
                except Exception as exc:
                    tr.stop()
                    log.exception("Could not start %s", src.name)
                    from .errors import friendly
                    what = "microphone" if src.name == "mic" else "meeting audio (speakers)"
                    self._publish(Notice("sources", f"Could not open the {what}: {friendly(exc)}"))
            if not self.active_sources:
                raise RuntimeError("No audio source could be opened")
            self._running = True
            self.started_at = datetime.now()
            self._publish(Status(
                "listening", "Input: " + " + ".join(s.device_name for s in self.active_sources),
                device=self.runner.device_desc, model=self.runner.model_name,
            ))
        except Exception as exc:
            log.exception("Engine failed to start")
            from .errors import friendly
            self._publish(Status("error", friendly(exc)))
            self.stop()

    def start_async(self) -> threading.Thread:
        t = threading.Thread(target=self.start, name="engine-start", daemon=True)
        t.start()
        return t

    def stop(self) -> None:
        for src in self.sources:
            try:
                src.stop()
            except Exception:
                log.exception("Stopping %s failed", src.name)
        for tr in self.transcribers:
            tr.stop()
        if self.speakers is not None:
            try:
                self.speakers.finish_session()
            except Exception:
                log.exception("Could not save voiceprints")
        if self.notes is not None:
            self.notes.close()
        if self._running:
            self._running = False
            self._publish(Status("stopped", "Not listening"))
