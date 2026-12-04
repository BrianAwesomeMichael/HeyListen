"""Meeting notes, always saved locally as Markdown.

The file is rewritten (atomically) a moment after every finished line, so
nothing is lost if the app crashes, and speaker names fixed later in the
meeting are fixed in earlier lines too.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .events import Caption, Event, SpeakerUpdate, Term
from .screenshots import is_video

log = logging.getLogger(__name__)

SOURCE_LABELS = {"mic": "Room", "system": "Meeting audio"}
MERGE_GAP_S = 20.0   # consecutive lines by one speaker within this gap form one paragraph


@dataclass
class Line:
    id: int
    start: datetime
    speaker_id: int | None
    source: str
    text: str


def safe_filename(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", name).strip(" .-") or "Meeting"


def shot_markdown(when: datetime, rel: str) -> str:
    if is_video(rel):
        return f"**{when:%H:%M:%S}** [▶ Screen recording]({_link(rel)})"
    return f"**{when:%H:%M:%S}**  \n![Screenshot {when:%H:%M:%S}]({_link(rel)})"


def _link(rel: str) -> str:
    return "<" + rel + ">"


class NotesWriter:
    def __init__(self, folder: Path, title: str = "", started: datetime | None = None, delay_s: float = 1.0,
                 meeting=None):
        self.meeting = meeting
        self.started = started or datetime.now()
        self.title = title or f"Meeting {self.started:%H-%M}"
        self.folder = folder
        self.path = self._unique_path()
        self.delay_s = delay_s
        self.lines: dict[int, Line] = {}
        self.speakers: dict[int, SpeakerUpdate] = {}
        self.terms: dict[str, Term] = {}
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self.ended: datetime | None = None
        self.off_record = False                  # "Don't save this meeting": write nothing, remove what exists
        self.shots: list[tuple[datetime, str]] = []   # screenshots: (when, path relative to the notes file)
        self.extra_sections: list[str] = []      # Markdown added after the meeting (summary, to-dos)
        self.review_md = ""                      # "How I did": your performance review
        self.kind = ""                           # meeting type: Discovery, Kickoff, ...
        self.job = ""                            # project it belongs to (later: a ClickUp task)

    @property
    def files_dir(self) -> Path:
        """Folder next to the notes file for screenshots."""
        return self.folder / f"{self.path.stem} files"

    def add_screenshot(self, when: datetime, path: Path, external: bool = False) -> None:
        """external: taken outside HeyListen (Win+Shift+S, PrtScn, a screen recording) and copied in."""
        try:
            rel = path.relative_to(self.folder).as_posix()
        except ValueError:
            rel = path.as_posix()            # a big recording linked where it is
        with self._lock:
            self.shots.append((when, rel))
        self._schedule()

    def set_off_record(self, on: bool) -> None:
        with self._lock:
            self.off_record = on
        if on:
            self.delete()
        else:
            self._schedule()

    def delete(self) -> None:
        """Remove the notes file and its screenshots."""
        import shutil

        for p in (self.path, self.path.with_suffix(".md.tmp")):
            try:
                p.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("Could not delete %s: %s", p, exc)
        if self.files_dir.exists():
            shutil.rmtree(self.files_dir, ignore_errors=True)

    def move_to(self, folder: Path) -> None:
        """The meeting belongs to another client: move the notes (and screenshots) there."""
        import shutil

        if folder == self.folder:
            return
        old_path, old_files = self.path, self.files_dir
        with self._lock:
            self.folder = folder
            self.path = self._unique_path()
        folder.mkdir(parents=True, exist_ok=True)
        if old_files.exists():
            shutil.move(str(old_files), str(self.files_dir))
        if old_path.exists():
            old_path.unlink()
        self.write()

    def _unique_path(self) -> Path:
        base = safe_filename(f"{self.started:%Y-%m-%d} {self.title}")
        path = self.folder / f"{base}.md"
        n = 2
        while path.exists():
            path = self.folder / f"{base} ({n}).md"
            n += 1
        return path

    # ---- events ------------------------------------------------------------
    def __call__(self, ev: Event) -> None:
        changed = False
        with self._lock:
            if isinstance(ev, Caption) and ev.final:
                if ev.text:
                    self.lines[ev.id] = Line(ev.id, self.started + timedelta(seconds=ev.start_s),
                                             ev.speaker_id, ev.source, ev.text)
                else:
                    self.lines.pop(ev.id, None)   # retracted (echo or noise)
                changed = True
            elif isinstance(ev, SpeakerUpdate):
                self.speakers[ev.speaker_id] = ev
                changed = any(l.speaker_id == ev.speaker_id for l in self.lines.values())
            elif isinstance(ev, Term):
                self.terms[ev.key] = ev
                changed = True
        if changed:
            self._schedule()

    def _schedule(self) -> None:
        with self._lock:
            if self._timer is None:
                self._timer = threading.Timer(self.delay_s, self.write)
                self._timer.daemon = True
                self._timer.start()

    # ---- output ---------------------------------------------------------------
    def speaker_name(self, line: Line) -> str:
        sp = self.speakers.get(line.speaker_id) if line.speaker_id is not None else None
        if sp is None:
            return SOURCE_LABELS.get(line.source, line.source)
        return sp.display

    def render(self) -> str:
        with self._lock:
            lines = sorted(self.lines.values(), key=lambda l: (l.start, l.id))
            terms = [t for t in self.terms.values() if not t.known]
            people = list(dict.fromkeys(s.display for s in self.speakers.values()
                                        if any(l.speaker_id == s.speaker_id for l in lines)))
        end = self.ended or (lines[-1].start if lines else self.started)
        out = [f"# {self.title}", "",
               f"{self.started:%A %d %B %Y} · {self.started:%H:%M}–{end:%H:%M}"
               + (f" · Speakers: {', '.join(people)}" if people else ""), "",
               "_Saved automatically by HeyListen. Machine transcript: check before relying on it._", ""]
        tags = [f"**Type:** {self.kind}" if self.kind else "", f"**Job:** {self.job}" if self.job else ""]
        if any(tags):
            out += [" · ".join(t for t in tags if t), ""]
        m = self.meeting
        if m is not None:
            out += [f"**Calendar:** {m.start:%H:%M}–{m.end:%H:%M}"
                    + (f" · **Client:** {m.client}" if m.client not in ("Unsorted",) else ""), ""]
            if m.external:
                out += ["**Attendees:** " + ", ".join(
                    f"{p.name} ({p.email})" if p.email else p.name for p in m.external), ""]
            if m.internal:
                out += ["**Us:** " + ", ".join(p.name for p in m.internal), ""]
            if m.agenda:
                out += ["## Agenda", ""] + [f"- {a}" for a in m.agenda] + [""]
        for section in self.extra_sections:     # summary and to-dos: what you read first
            out += [section.rstrip(), ""]
        if self.review_md:
            out += [self.review_md.rstrip(), ""]
        shots = sorted(self.shots)
        if shots:
            out += ["## Screenshots", "", f"_{len(shots)} taken during the meeting, copied here with the notes._", ""]
            for when, rel in shots:
                out += [shot_markdown(when, rel), ""]
        out += ["## Transcript", ""]
        prev_name, prev_end, para = None, None, []
        pending = list(shots)
        for l in lines:
            while pending and pending[0][0] <= l.start:
                when, rel = pending.pop(0)
                if para:
                    out += [" ".join(para), ""]
                    para, prev_name = [], None
                out += [f"_{when:%H:%M:%S} · {'screen recording' if is_video(rel) else 'screenshot'} taken "
                        f"(see Screenshots)_", ""]
            name = self.speaker_name(l)
            if name == prev_name and prev_end and (l.start - prev_end).total_seconds() < MERGE_GAP_S:
                if not para[-1].rstrip().endswith((".", "?", "!", ",", ":", ";")):
                    para[-1] = para[-1].rstrip() + "."
                para.append(l.text)
            else:
                if para:
                    out += [" ".join(para), ""]
                para = [f"**{l.start:%H:%M:%S} {name}:** {l.text}"]
            prev_name, prev_end = name, l.start
        if para:
            out += [" ".join(para), ""]
        if terms:                                # learned during the meeting: last, folded in the viewer
            out += ["## Terms to know", ""]
            for t in terms:
                definition = t.definition or "(no definition found)"
                src = f" _({t.source})_" if t.source and t.source not in ("glossary", "yours") else ""
                out.append(f"- **{t.term}**: {definition}{src}")
            out.append("")
        return "\n".join(out)

    def write(self) -> None:
        with self._lock:
            self._timer = None
            empty = not self.lines and not self.shots
            off = self.off_record
        if empty or off:
            return   # nothing said yet, or "Don't save this meeting"
        text = self.render()
        tmp = self.path.with_suffix(".md.tmp")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp.write_text(text, encoding="utf-8")
        except OSError:
            log.exception("Could not save notes to %s", self.path)
            return
        # Dropbox (or an editor) can hold the file for a moment while it syncs: retry, then write in place.
        for attempt in range(5):
            try:
                tmp.replace(self.path)
                return
            except PermissionError:
                time.sleep(0.2 * (attempt + 1))
            except OSError:
                break
        try:
            self.path.write_text(text, encoding="utf-8")
            tmp.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("Could not save notes to %s (will retry on the next line): %s", self.path, exc)
            self._schedule()

    def close(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self.ended = datetime.now()
        self.write()
