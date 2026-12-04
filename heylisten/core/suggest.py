"""Suggested replies from Claude.

Triggered by the hotkey (Ctrl+Shift+Space) or, if enabled, when someone asks
you a question. Sends only the last ~60 seconds of transcript, redacted. The
reply is always a draft: you decide what to say.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

from ..config import SuggestConfig
from .events import Suggestion
from .naming import find_address
from .redact import Redaction, Redactor

log = logging.getLogger(__name__)

SYSTEM = (
    "You help the user, shown as 'Me', take part in a live work meeting, often a healthcare care-team meeting. "
    "You get a short, partly anonymized transcript: 'Person A', 'Person B' and so on are other people; "
    "[NAME], [DATE], [ID] mark removed details. The transcript is machine speech recognition and may have errors. "
    "You may also get the meeting's agenda and passages from Me's own reference documents; use them to keep "
    "the reply on topic and accurate. "
    "Write exactly what Me could say next: one or two short, natural spoken sentences in plain language. "
    "No preamble, no quotes, no options. Do not invent facts, numbers, results or patient details that are not "
    "in the transcript. If a good answer needs information Me may not have, give a brief honest reply or a "
    "clarifying question instead."
)

MODES = {
    "reply": "Draft what Me could say next.",
    "shorter": "Make this draft reply shorter and simpler, keeping its meaning:\n{previous}",
    "question": "Instead of answering, suggest one good clarifying question Me could ask next.",
}


@dataclass
class Line:
    at: float           # time.monotonic() when the line ended
    speaker: str        # display name, or "Me"
    text: str
    is_me: bool


def is_question_for_me(text: str, is_me: bool, my_name: str, mode: str) -> bool:
    """Should an automatic suggestion run for this line?"""
    if is_me or mode == "off" or not text.rstrip().endswith("?"):
        return False
    if mode == "any_question":
        return True
    if not my_name:
        return False
    first = my_name.split()[0].lower()
    addressed = find_address(text)
    return bool(re.search(rf"\b{re.escape(first)}\b", text, re.I)) or bool(addressed and addressed.lower().startswith(first))


class Suggester:
    def __init__(self, cfg: SuggestConfig, claude, publish: Callable[[Suggestion], None],
                 redactor: Redactor | None = None):
        self.cfg = cfg
        self.claude = claude
        self.publish = publish
        self.redactor = redactor or Redactor()
        self.lines: deque[Line] = deque(maxlen=200)
        self.names: set[str] = set()
        self.meeting = None            # Meeting from the calendar: title, client, agenda
        self.knowledge = None          # Knowledge: your reference documents
        self.knowledge_chars = 3000
        self.last_sources: list[str] = []   # reference files used in the last suggestion
        self.history: list[dict] = []       # suggestions given this meeting, for feedback afterwards
        self.feedback = None                # SuggestionFeedback: your past ratings, used to do better
        self._ids = itertools.count(1)
        self._last_auto = 0.0
        self._last_text = ""
        self._lock = threading.Lock()
        self._busy = False

    def add_line(self, speaker: str, text: str, is_me: bool) -> None:
        with self._lock:
            self.lines.append(Line(time.monotonic(), "Me" if is_me else speaker, text, is_me))

    def on_final(self, speaker: str, text: str, is_me: bool) -> None:
        self.add_line(speaker, text, is_me)
        if not self.cfg.enabled:
            return
        if is_question_for_me(text, is_me, self.cfg.my_name, self.cfg.auto):
            now = time.monotonic()
            if now - self._last_auto >= self.cfg.min_gap_s:
                self._last_auto = now
                self.request("reply", "You were asked a question")

    def recent_lines(self) -> list[Line]:
        cutoff = time.monotonic() - self.cfg.context_s
        with self._lock:
            return [l for l in self.lines if l.at >= cutoff] or list(self.lines)[-6:]

    def build_prompt(self, mode: str) -> tuple[str, Redaction]:
        """Redact line by line (so each line start counts as a sentence start) and
        replace speaker names with the same placeholders as in the text."""
        names = set(self.names)
        me = self.cfg.my_name
        if me:
            names.add(me)
        restore = Redaction("")
        out = []
        lines = self.recent_lines()
        context = []
        if self.meeting is not None:
            m = self.meeting
            title = self.redactor.redact(m.title, names, me=me).text
            client = m.client if m.client not in ("Internal", "Unsorted", "Other") else ""
            context.append(f"Meeting: {title}" + (f" (client: {client})" if client else ""))
            if m.agenda:
                agenda = "\n".join(f"- {self.redactor.redact(a, names, me=me).text}" for a in m.agenda)
                context.append(f"Agenda:\n{agenda}")
        self.last_sources = []
        if self.knowledge is not None:
            self.knowledge.reload()
            query = " ".join(l.text for l in lines) + " " + " ".join(self.meeting.agenda if self.meeting else [])
            passages = self.knowledge.search(query, max_chars=self.knowledge_chars)
            if passages:
                self.last_sources = list(dict.fromkeys(p.source for p in passages))
                refs = "\n\n".join(f"[{p.source}]\n{p.text}" for p in passages)
                context.append("Reference notes from Me's own documents (use them when relevant; "
                               f"prefer their wording and facts):\n{refs}")
        for line in lines:
            if line.is_me or self.redactor.is_me(line.speaker, me):
                who = "Me"
            elif line.speaker in names:
                who = self.redactor.person(line.speaker)
                restore.people[who] = line.speaker.split()[0]   # replies use first names
            else:
                who = line.speaker            # "Speaker 2", "Meeting", "Room"
            red = self.redactor.redact(line.text, names, me=me)
            restore.people.update(red.people)
            out.append(f"{who}: {red.text}")
        if self.feedback is not None:
            block = self.feedback.prompt_block(lambda t: self.redactor.redact(t, names, me=me).text)
            if block:
                context.append(block)
        prev = self.redactor.redact(self._last_text, names, me=me)
        restore.people.update(prev.people)
        restore.people.pop("Me", None)   # never turn "Me" in a reply into your name
        ask = MODES[mode].format(previous=prev.text)
        transcript = "\n".join(out)
        restore.text = transcript
        head = "\n\n".join(context) + "\n\n" if context else ""
        return f"{head}Meeting transcript (most recent last):\n{transcript}\n\n{ask}", restore

    def request(self, mode: str = "reply", reason: str = "") -> None:
        """Ask for a suggestion in the background; publishes thinking -> ready/error."""
        sid = next(self._ids)
        ok, why = self.claude.available() if self.claude else (False, "No Claude client")
        if not ok:
            self.publish(Suggestion(sid, "off", mode=mode, reason=reason, error=why))
            return
        if mode == "shorter" and not self._last_text:
            mode = "reply"
        if self._busy:
            return
        self._busy = True
        self.publish(Suggestion(sid, "thinking", mode=mode, reason=reason))

        def run():
            try:
                prompt, red = self.build_prompt(mode)
                log.debug("Suggestion prompt:\n%s", prompt)
                t0 = time.perf_counter()
                text = red.restore(self.claude.complete(SYSTEM, prompt, max_tokens=2000))
                log.info("Suggestion in %.1f s", time.perf_counter() - t0)
                self._last_text = text
                heard = [f"{l.speaker}: {l.text}" for l in self.recent_lines()[-4:]]
                self.history.append({"id": sid, "mode": mode, "reason": reason, "text": text, "heard": heard,
                                     "at": time.strftime("%H:%M:%S")})
                used = f" · used {', '.join(self.last_sources)}" if self.last_sources else ""
                self.publish(Suggestion(sid, "ready", text=text, mode=mode, reason=reason + used))
            except Exception as exc:
                from .errors import report
                self.publish(Suggestion(sid, "error", mode=mode, reason=reason,
                                        error=report(log, exc, context="Suggestion")))
            finally:
                self._busy = False

        threading.Thread(target=run, name="suggest", daemon=True).start()
