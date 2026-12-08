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
from .cleanup import (
    fix_name_spelling, is_echo, is_name_salad, name_tokens, plausible_name, remove_name_runs, strip_repeat, words,
)
from .events import Caption, Event, Notice, SpeakerUpdate, Status
from .knowledge import Knowledge, reference_folders
from .llm import Claude
from .meeting import Meeting, meeting_type, type_names
from .naming import NameGuesser
from .notes import NotesWriter
from .people import PeopleBook, resolve_name
from .redact import Redactor
from .suggest import Suggester
from .transcriber import StreamingTranscriber, WhisperRunner

log = logging.getLogger(__name__)

MIC_ME = "__mic__"     # "which voice is you": everything said into my microphone
ECHO_WINDOW_S = 25.0   # a long call line can finish well after the mic's copy of its first half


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


def _log_gpu_memory() -> None:
    """For the log: how full the graphics card is (a full card makes the local model crawl)."""
    import subprocess
    import sys
    if sys.platform == "darwin":   # no NVIDIA card on a Mac; don't start a process to find that out
        return
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        used, total = (int(x) for x in out.splitlines()[0].split(","))
        (log.warning if total - used < 1500 else log.info)(
            "Graphics card memory: %.1f of %.1f GB used", used / 1024, total / 1024)
    except Exception:
        pass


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
        from .feedback import SuggestionFeedback
        self.suggester.feedback = SuggestionFeedback(config.data_path / "suggestion_feedback.json")
        if config.suggestions.local_model:
            from .local_llm import LocalModel
            self.suggester.local = LocalModel(config.suggestions.local_model, config.suggestions.local_url,
                                              config.suggestions.my_name)
            self.suggester.local.warm_up()      # load it onto the graphics card now, not on the first question
            if not config.terms.ollama_model:   # term definitions: the local model first, Claude if it can't
                import dataclasses as _dc
                config = _dc.replace(config, terms=_dc.replace(config.terms, ollama_model=config.suggestions.local_model,
                                                                ollama_url=config.suggestions.local_url))
                self.config = config
        if config.cloud.local_only:     # nothing goes to Claude: the local model does it all
            from .local_llm import LocalAsClaude
            self.claude = LocalAsClaude(self.suggester.local)
            self.suggester.claude = self.claude
        from .ideas import IdeaCoach
        me_name = config.suggestions.my_name
        self.ideas = IdeaCoach(config.suggestions, self._publish, self.suggester.local, self.claude,
                               config.company.name,
                               redact=lambda t: self.redactor.redact(t, self.suggester.names, me=me_name).text)
        self.ideas.meeting = meeting
        self.ideas.feedback = self.suggester.feedback
        self.client = meeting.client if meeting else "Unsorted"
        title = notes_title or (meeting.title if meeting else "")
        self.kind = (meeting.kind if meeting and meeting.kind else
                     meeting_type(title, self.client, config.meeting_types) if title else "")
        self.job = ""                     # the project this meeting belongs to (chosen after the meeting)
        self.knowledge: Knowledge | None = None
        if config.knowledge.enabled:
            self.knowledge = Knowledge(reference_folders(config.notes_path, self.client, config.knowledge.folder_name),
                                       kind=self.kind, kinds=type_names(config.meeting_types or None))
            self.suggester.knowledge = self.knowledge
            self.suggester.knowledge_chars = config.knowledge.max_chars
        self.notes: NotesWriter | None = None
        self.notes_title = notes_title or (meeting.title if meeting else "") or config.notes.title
        self._final_lock = threading.Lock()
        self._recent: deque = deque(maxlen=60)   # (t, source, caption id, words) of recent finals
        self._last_final: dict[str, tuple[float, str]] = {}   # source -> (end_s, text)
        self._partials: dict[str, tuple[float, list[str]]] = {}   # source -> (time, words) of the live line
        self._shown_mic_partials: set[int] = set()
        self._first_names: list[str] = []
        self._full_names: list[str] = []
        self._name_tokens: set[str] = set()
        self._refresh_names()
        self.record_audio = config.audio.record   # keep the meeting's audio (testing only; off by default)
        self.recorder = None
        self.last_recording = None
        self.off_record = False                   # "Don't save this meeting"
        self._running = False
        self.started_at: datetime | None = None
        # Every finished line, for the end-of-meeting review: id -> (start_s, end_s, speaker_id, source, text)
        self.transcript: dict[int, tuple[float, float, int | None, str, str]] = {}
        self._captions: dict[int, Caption] = {}   # finished lines, to relabel one later
        self.subscribe(self._record)

    def _record(self, ev: Event) -> None:
        if isinstance(ev, Caption) and ev.final:
            if ev.text:
                self.transcript[ev.id] = (ev.start_s, ev.end_s, ev.speaker_id, ev.source, ev.text)
                self._captions[ev.id] = ev
            else:
                self.transcript.pop(ev.id, None)   # retracted echo or noise
                self._captions.pop(ev.id, None)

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
        if self.mic_is_me() and any(v[0] == self.my_display() for v in voices):
            return self.my_display()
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

        """me: a voice's display name, or MIC_ME for "everything on my microphone"."""
        out = []
        for start, end, sid, source, text in sorted(self.transcript.values(), key=lambda t: t[0]):
            who = self.speaker_display(sid, source)
            mine = source == "mic" if me == MIC_ME else who == me
            out.append(TLine(start, end, "Me" if mine and me == MIC_ME else who, text, mine, source))
        return out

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
        self.speakers.background = True     # re-sorting voices never holds up captions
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
        # No Whisper hints: passing names made Whisper print the list of names during quiet
        # moments. Names are spelled right afterwards instead (fix_name_spelling).
        self.runner.hotwords = ""
        self._first_names = list(dict.fromkeys(n.split()[0] for n in attendees + voices if n))
        self._full_names = [n for n in dict.fromkeys(attendees + voices) if " " in n]
        self._name_tokens = name_tokens(attendees + voices)
        self.suggester.names = set(attendees) | set(voices) | {n.split()[0] for n in attendees}

    def rename_speaker(self, speaker_id: int, name: str | None) -> None:
        """The user named (or un-named) a voice. Safe to call from any thread."""
        if self.speakers is not None:
            self.speakers.set_name(speaker_id, name, "named", "you")

    def split_line(self, caption_id: int, name: str) -> int:
        """"This line is someone else": move it (and lines that sound like it) to that person."""
        if self.speakers is None:
            return 0
        moved = self.speakers.split_line(caption_id, name)
        for lid, sid in moved:
            cap = self._captions.get(lid)
            if cap is not None:
                self._publish(dataclasses.replace(cap, speaker_id=sid))
        return len(moved)

    def resolve(self, heard: str) -> str:
        """A heard first name -> the full name of a matching attendee or known person."""
        return resolve_name(heard, self.meeting.attendees if self.meeting else [], self.people)

    def known_names(self) -> list[str]:
        """Names to offer when naming a voice: today's attendees first, then known voices, then everyone else."""
        names = [self.config.suggestions.my_name] if self.config.suggestions.my_name else []
        if self.meeting:
            names += [p.name for p in self.meeting.external] + [p.name for p in self.meeting.internal]
        if self.speakers is not None:
            names += self.speakers.known_names()
        names += self.people.names(self.client)[:40]
        return list(dict.fromkeys(n for n in names if n))

    def speaker_display(self, speaker_id: int | None, source: str) -> str:
        if self.speakers is not None and speaker_id is not None:
            sp = self.speakers.root(speaker_id)
            if sp is not None:
                return sp.update_event().display
        if source == "mic" and self.mic_is_me():
            return self.my_display()
        return {"mic": "Room", "system": "Meeting"}.get(source, source)

    def my_display(self) -> str:
        return self.config.suggestions.my_name.strip() or "Me"

    def mic_is_me(self) -> bool:
        """On a call (meeting audio is being captured too), whoever talks into the mic is you."""
        mode = self.config.speakers.mic_is_me
        if mode == "never":
            return False
        if mode == "always":
            return True
        return any(s.name == "system" for s in self.active_sources) and \
            any(s.name == "mic" for s in self.active_sources)

    def is_me(self, speaker_id: int | None, source: str = "") -> bool:
        if source == "mic" and self.mic_is_me():
            return True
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

    def hide_term(self, key: str, days: int = 1) -> None:
        if self.terms is not None:
            self.terms.hide(key, days)

    def rate(self, kind: str, text: str, verdict: str, source: str = "", note: str = "", better: str = "",
             heard: list[str] | None = None) -> None:
        """👍 / 👎 on a reply, an idea or the summary; verdict "" takes the rating back."""
        fb = self.suggester.feedback
        if fb is None or not text:
            return
        if not verdict:
            fb.remove(text, kind)
            return
        title = self.meeting.title if self.meeting is not None else ""
        fb.add(text, verdict, note=note, better=better, meeting=title, heard=heard, kind=kind, source=source)

    def like_term(self, key: str, on: bool = True) -> None:
        if self.terms is not None:
            self.terms.like(key, on)

    def ignore_term(self, key: str) -> None:
        if self.terms is not None:
            self.terms.ignore(key)

    def wrong_term(self, key: str) -> bool:
        return self.terms.wrong(key) if self.terms is not None else False

    def set_term_definition(self, key: str, definition: str) -> None:
        if self.terms is not None:
            self.terms.set_definition(key, definition)

    def ideas_now(self, kind: str = "join in") -> None:
        """You asked: something to say now, or small talk."""
        self.ideas.request(kind, "Small talk" if kind == "small talk" else "Asked by you", asked=True)

    def suggest(self, mode: str = "reply", reason: str = "Asked by you") -> None:
        self.suggester.request(mode, reason)

    def cloud_status(self) -> tuple[bool, str]:
        return self.claude.available()

    # ---- transcript pipeline ---------------------------------------------------------
    def _is_echo(self, cap: Caption) -> bool:
        """With speakers (not headphones), the mic hears the meeting audio too, and
        transcribes it a little differently and split in different places. Keep the
        clean system-audio copy; drop (or retract) mic lines mostly covered by it."""
        if not self.config.audio.drop_echo or len(self.active_sources) < 2:
            return False
        now, ws = time.monotonic(), words(cap.text)
        recent = [r for r in self._recent if now - r[0] <= ECHO_WINDOW_S]
        self._recent = deque(recent, maxlen=60)
        calls = [r[3] for r in recent if r[1] == "system"]
        if cap.source == "mic":
            if is_echo(ws, calls):
                return True
        elif cap.source == "system":
            for r in [r for r in recent if r[1] == "mic"]:
                if is_echo(r[3], calls + [ws]):
                    # The call copy arrived second: take the earlier mic line back.
                    self._recent.remove(r)
                    self.transcript.pop(r[2], None)
                    log.info("Retracted mic echo: %s", " ".join(r[3]))
                    self._publish(Caption(id=r[2], text="", final=True, source="mic", start_s=0, end_s=0))
        self._recent.append((now, cap.source, cap.id, ws))
        return False

    def _mic_partial_is_echo(self, cap: Caption) -> bool:
        if not self.config.audio.drop_echo or len(self.active_sources) < 2:
            return False
        now = time.monotonic()
        calls = [r[3] for r in self._recent if r[1] == "system" and now - r[0] <= ECHO_WINDOW_S]
        t, sys_partial = self._partials.get("system", (0.0, []))
        if now - t <= 6.0:
            calls.append(sys_partial)
        return is_echo(words(cap.text), calls)

    def _clean(self, cap: Caption) -> str:
        """Fix what Whisper gets wrong before anyone sees the line."""
        text = cap.text
        if is_name_salad(text, self._name_tokens):
            log.info("Dropped made-up names: %s", text)
            return ""
        text = remove_name_runs(text, self._full_names)
        prev = self._last_final.get(cap.source)
        if prev and cap.start_s - prev[0] < 3.0:
            stripped = strip_repeat(prev[1], text)
            if stripped != text:
                log.info("Removed repeated words: %r -> %r", text, stripped)
                text = stripped
        text = fix_name_spelling(text, self._first_names)
        return text

    def _plausible(self, name: str, confirmed: bool) -> bool:
        known = self.known_names()
        if confirmed and not any(name.split()[0].lower() == k.split()[0].lower() for k in known):
            return plausible_name(name, [])     # "I'm Priya": fine even if we have never met
        return plausible_name(name, known)

    def _on_transcript(self, event: Event, audio: np.ndarray | None) -> None:
        if not isinstance(event, Caption):
            self._publish(event)
            return
        if not event.final:
            self._partials[event.source] = (time.monotonic(), words(event.text))
            if event.source == "mic" and self._mic_partial_is_echo(event):
                # The mic is hearing the call: don't show a second live copy of what they say.
                if event.id in self._shown_mic_partials:
                    self._shown_mic_partials.discard(event.id)
                    self._publish(Caption(id=event.id, text="", final=True, source="mic", start_s=0, end_s=0))
                return
            if event.source == "mic":
                self._shown_mic_partials.add(event.id)
            if self.speakers is not None and event.source == "mic" and self.mic_is_me():
                event = dataclasses.replace(event, speaker_id=self.speakers.me_speaker(self.my_display()))
            elif self.speakers is not None and audio is not None and event.text:
                try:
                    event = dataclasses.replace(event, speaker_id=self.speakers.identify(
                        audio, commit=False, source=event.source))
                except Exception:
                    log.exception("Speaker peek failed")
            self._publish(event)
            if event.text and (event.source == "system" or not self.mic_is_me()):
                try:   # your name heard while they're still talking: pop up now, not after they finish
                    self.suggester.on_partial(event.id, self.speaker_display(event.speaker_id, event.source),
                                              event.text, self.is_me(event.speaker_id, event.source))
                except Exception:
                    log.exception("Early suggestion failed")
            return

        with self._final_lock:   # finals from mic and system are processed one at a time
            if event.text:
                cleaned = self._clean(event)
                if cleaned != event.text:
                    event = dataclasses.replace(event, text=cleaned)
            if event.text and self._is_echo(event):
                log.info("Dropped mic echo of meeting audio: %s", event.text)
                event = dataclasses.replace(event, text="")
            if event.text:
                self._last_final[event.source] = (event.end_s, event.text)
            mine = event.source == "mic" and self.mic_is_me()
            if event.text and mine and self.speakers is not None:
                event = dataclasses.replace(event, speaker_id=self.speakers.me_speaker(self.my_display()))
            elif event.text and self.speakers is not None and audio is not None:
                try:
                    sid = self.speakers.identify(audio, commit=True, source=event.source, line_id=event.id)
                    event = dataclasses.replace(event, speaker_id=sid)
                    for lid, new in self.speakers.take_moves():     # voices re-sorted: relabel earlier lines
                        if lid == event.id:
                            event = dataclasses.replace(event, speaker_id=new)
                            continue
                        cap = self._captions.get(lid)
                        if cap is not None:
                            self._publish(dataclasses.replace(cap, speaker_id=new))
                except Exception:
                    log.exception("Speaker identification failed")
            if event.text and self.speakers is not None and self.config.speakers.auto_name:
                try:
                    sid = event.speaker_id
                    for g in self.guesser.observe(sid, event.text, event.end_s, self.speakers.name_of(sid)):
                        full = self.resolve(g.name)
                        if not self._plausible(full, g.confirmed):
                            log.info("Ignored name guess %r (not someone in this meeting)", full)
                            continue
                        log.info("Name guess: Speaker %s is %s (%s)", g.speaker_id, full, g.reason)
                        self.speakers.apply_guess(g.speaker_id, full, g.confirmed)
                except Exception:
                    log.exception("Name guessing failed")
            if event.text and self.terms is not None:
                try:
                    event = dataclasses.replace(event, terms=self.terms.scan(event.text, self.known_names()))
                except Exception:
                    log.exception("Term scan failed")
            self._publish(event)
            if event.text:
                who = self.speaker_display(event.speaker_id, event.source)
                mine = self.is_me(event.speaker_id, event.source)
                self.suggester.on_final(who, event.text, mine, event.id)
                try:
                    self.ideas.on_line(who, event.text, mine)
                except Exception:
                    log.exception("Ideas failed")

    # ---- lifecycle -------------------------------------------------------------------
    def start(self) -> None:
        """Load the models and start listening. Blocks until listening."""
        try:
            if self.config.notes.enabled:
                self.notes = NotesWriter(self.config.notes_path / self.client, self.notes_title, datetime.now(),
                                         meeting=self.meeting)
                self.notes.kind = self.kind
                self.subscribe(self.notes)
                self._publish(Notice("notes", f"Notes auto-save to {self.notes.path}", str(self.notes.path)))
            if self.config.terms.enabled:
                from .terms import DefinitionLookup, Glossary, TermsService

                glossary = Glossary(self.config.data_path / "glossary.json")
                lookup = DefinitionLookup(self.config.terms, self.config.cloud, self.claude,
                                          about=self.config.company.about)
                me = self.config.suggestions.my_name
                self.terms = TermsService(self.config.terms, glossary, lookup, self._publish,
                                          redact=lambda t: self.redactor.redact(t, self.suggester.names, me=me).text)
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
            _log_gpu_memory()
            if self.notes is not None:
                self.notes.started = datetime.now()   # caption times count from here
            if self.record_audio:
                self.set_recording(True)
            for src, tr in zip(self.sources, self.transcribers):
                try:
                    tr.start()
                    src.start(self._tap(src.name, tr.feed))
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
            self.ideas.started = self.ideas.last_me = time.monotonic()
            self._publish(Status(
                "listening", "Input: " + " + ".join(s.device_name for s in self.active_sources),
                device=self.runner.device_desc, model=self.runner.model_name,
            ))
        except Exception as exc:
            log.exception("Engine failed to start")
            from .errors import friendly
            self._publish(Status("error", friendly(exc)))
            self.stop()

    # ---- don't save / screenshots ---------------------------------------------------------
    def set_off_record(self, on: bool) -> None:
        """Don't save this meeting: notes and screenshots are deleted, nothing is reviewed."""
        self.off_record = on
        if self.notes is not None:
            self.notes.set_off_record(on)
        log.info("Off the record: %s", on)

    def screenshot_path(self):
        if self.notes is None or self.off_record:
            return None
        return self.notes.files_dir / f"{datetime.now():%H-%M-%S}.png"

    def add_screenshot(self, path) -> None:
        if self.notes is not None:
            self.notes.add_screenshot(datetime.now(), path)

    def _import_screenshots(self) -> None:
        """Screenshots and screen recordings you took between Start and End go with the notes."""
        if not self.config.notes.import_screenshots or self.off_record or self.notes is None:
            return
        try:
            from .screenshots import import_shots, screenshot_folders
            start = self.started_at or self.notes.started
            import_shots(self.notes, start, datetime.now(), screenshot_folders(self.config.notes.screenshot_folders))
        except Exception:
            log.exception("Could not copy this meeting's screenshots")

    def delete_meeting(self) -> None:
        """Delete everything this meeting saved: notes, screenshots, and its audio if recorded."""
        import shutil

        self.off_record = True
        if self.notes is not None:
            self.notes.delete()
        if self.last_recording is not None:
            shutil.rmtree(self.last_recording, ignore_errors=True)
        self.transcript.clear()

    # ---- optional audio recording (testing) --------------------------------------------
    def _tap(self, name: str, feed):
        def tapped(block):
            rec = self.recorder
            if rec is not None:
                rec.write(name, block)
            feed(block)
        return tapped

    def set_recording(self, on: bool) -> str:
        """Start or stop keeping this meeting's audio. Returns the folder."""
        from .recorder import MeetingRecorder

        if on and self.recorder is None:
            self.recorder = MeetingRecorder(self.config.data_path / "recordings", self.notes_title or "Meeting")
            log.info("Recording meeting audio to %s", self.recorder.folder)
        elif not on and self.recorder is not None:
            rec, self.recorder = self.recorder, None
            rec.close()
            self.last_recording = rec.folder
            return str(rec.folder)
        return str(self.recorder.folder) if self.recorder else ""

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
            for lid, new in self.speakers.take_moves():      # a last re-sort after the last line
                cap = self._captions.get(lid)
                if cap is not None:
                    self._publish(dataclasses.replace(cap, speaker_id=new))
            try:
                self.speakers.finish_session()
            except Exception:
                log.exception("Could not save voiceprints")
        if self.notes is not None:
            self._import_screenshots()
            self.notes.close()
        self.set_recording(False)
        if self._running:
            self._running = False
            self._publish(Status("stopped", "Not listening"))
