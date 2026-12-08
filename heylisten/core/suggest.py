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
from ..osnames import ON_THIS_COMPUTER

log = logging.getLogger(__name__)

SYSTEM = (
    "You help the user, shown as 'Me', take part in a live work meeting, often a healthcare care-team meeting. "
    "You get a short, partly anonymized transcript: 'Person A', 'Person B' and so on are other people; "
    "[NAME], [DATE], [ID] mark removed details. The transcript is machine speech recognition and may have errors. "
    "You may also get the meeting's agenda and passages from Me's own reference documents; use them to keep "
    "the reply on topic and accurate. "
    "Answer in exactly two lines:\n"
    "ASK: what the others want from Me right now, in at most 12 words (or 'Nothing asked' if nobody asked Me "
    "anything)\n"
    "SAY: exactly what Me could say next: one or two short, natural spoken sentences in plain language.\n"
    "No preamble, no quotes, no options. Do not invent facts, numbers, results or patient details that are not "
    "in the transcript. If a good answer needs information Me may not have, give a brief honest reply or a "
    "clarifying question instead."
)

REQUEST = re.compile(
    r"^\s*(can|could|would|will|do|did|are|were|have|has|is|should|what|when|where|why|how|which|who)\b.*\byou(r)?\b"
    r"|\b(can|could|would|will) you\b|\bdo you (think|know|have|want)\b|\bwhat do you\b|\byour (thoughts|take)\b"
    r"|\b(thoughts|any update|status)\?\s*$", re.I)


def split_reply(text: str) -> tuple[str, str]:
    """'ASK: ...\nSAY: ...' -> (ask, reply). Older-style answers are all reply."""
    ask = re.search(r"(?im)^\s*ASK:\s*(.+)$", text)
    say = re.search(r"(?ims)^\s*SAY:\s*(.+)", text)
    if not say:
        return (ask.group(1).strip() if ask else ""), re.sub(r"(?im)^\s*ASK:.*$", "", text).strip()
    a = ask.group(1).strip() if ask else ""
    if a.lower().rstrip(".") in ("nothing asked", "nothing", "none"):
        a = ""
    return a, say.group(1).strip()


def says_name(text: str, my_name: str) -> bool:
    """Your first name in the words (also as Whisper often mishears it: Brian -> Bryan)."""
    if not my_name or not text:
        return False
    first = my_name.split()[0]
    if re.search(rf"\b{re.escape(first)}\b", text, re.I):
        return True
    from .cleanup import fix_name_spelling
    return bool(re.search(rf"\b{re.escape(first)}\b", fix_name_spelling(text, [first]), re.I))


def is_request(text: str) -> bool:
    t = text.strip()
    return t.endswith("?") or bool(REQUEST.search(t))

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


def is_question_for_me(text: str, is_me: bool, my_name: str, mode: str, i_just_spoke: bool = False) -> bool:
    """Should an automatic suggestion run for this line?

    Yes when it asks you by name ("Brian, can you check the renders" - no question mark needed),
    or when it asks "you" something right after you were talking (people often don't say your name)."""
    if is_me or mode == "off" or not text.strip():
        return False
    asks = is_request(text)
    if mode == "any_question":
        return asks
    if my_name:
        first = my_name.split()[0].lower()
        addressed = find_address(text)
        if addressed and addressed.lower().startswith(first):
            return True
        if says_name(text, my_name) and asks:
            return True
    return asks and i_just_spoke and bool(re.search(r"\byou(r)?\b", text, re.I))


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
        self._early: dict[int, int] = {}    # caption id -> suggestion id already popped up for it
        self.local = None                   # optional local model: unclear lines -> is it for Me?
        self._last_auto = 0.0
        self._last_text = ""
        self._lock = threading.Lock()
        self._busy = False

    def add_line(self, speaker: str, text: str, is_me: bool) -> None:
        with self._lock:
            self.lines.append(Line(time.monotonic(), "Me" if is_me else speaker, text, is_me))

    def i_just_spoke(self, within_s: float = 30.0) -> bool:
        now = time.monotonic()
        with self._lock:
            return any(l.is_me and now - l.at <= within_s for l in list(self.lines)[-8:])

    def on_partial(self, caption_id: int, speaker: str, text: str, is_me: bool) -> None:
        """While someone is still talking: your name -> pop up straight away ("Nolan is asking you...")."""
        if (not self.cfg.enabled or not self.cfg.early or is_me or self.cfg.auto == "off"
                or caption_id in self._early or self._busy):
            return
        if not says_name(text, self.cfg.my_name):
            return
        if time.monotonic() - self._last_auto < self.cfg.min_gap_s:
            return
        self._last_auto = time.monotonic()
        sid = next(self._ids)
        self._early[caption_id] = sid
        who = speaker if speaker and not speaker.startswith(("Speaker ", "Meeting", "Room")) else "Someone"
        self.publish(Suggestion(sid, "listening", reason=f"{who} said your name", heard=text[-160:]))

    def on_final(self, speaker: str, text: str, is_me: bool, caption_id: int | None = None) -> None:
        self.add_line(speaker, text, is_me)
        if not self.cfg.enabled:
            return
        early = self._early.pop(caption_id, None) if caption_id is not None else None
        if early is not None:
            if is_question_for_me(text, is_me, self.cfg.my_name, self.cfg.auto, self.i_just_spoke()) \
                    or says_name(text, self.cfg.my_name):
                self.request("reply", "You were asked", sid=early, fast=True)
            else:
                self.publish(Suggestion(early, "error", reason="", error="Your name came up, but nothing was asked."))
            return
        mine = is_question_for_me(text, is_me, self.cfg.my_name, self.cfg.auto, self.i_just_spoke())
        if not mine and self.local is not None and not is_me and is_request(text) \
                and re.search(r"\byou(r)?\b", text, re.I):
            lines = [(l.speaker, l.text) for l in self.recent_lines()[-6:]]

            def ask_local():       # in the background: captions never wait for the local model
                if self.local.is_for_me(lines):
                    self._asked()

            threading.Thread(target=ask_local, name="is-for-me", daemon=True).start()
            return
        if mine:
            self._asked()

    def _asked(self) -> None:
        now = time.monotonic()
        if now - self._last_auto >= self.cfg.min_gap_s:
            self._last_auto = now
            self.request("reply", "You were asked", fast=True)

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

    def request(self, mode: str = "reply", reason: str = "", sid: int | None = None, fast: bool = False) -> None:
        """Ask for a suggestion in the background; publishes thinking -> ready/error.
        fast: you were just asked something: the fastest model, so the card is there in a second or two."""
        sid = sid if sid is not None else next(self._ids)
        ok, why = self.claude.available() if self.claude else (False, "No Claude client")
        if not ok:
            self.publish(Suggestion(sid, "off", mode=mode, reason=reason, error=why))
            return
        if mode == "shorter" and not self._last_text:
            mode = "reply"
        if self._busy:
            return
        self._busy = True
        self._early.clear()
        self.publish(Suggestion(sid, "thinking", mode=mode, reason=reason))

        only_local = getattr(self.claude, "is_local", False)     # [cloud] local_only: no race, it's the one answer
        local = self.local if (mode == "reply" and self.cfg.local_first and self.local is not None and not only_local
                                and getattr(self.local, "usable", False)) else None
        race = {"claude": False, "local": None}    # Claude's answer always wins; the local one only goes first
        lock = threading.Lock()

        def run_local(prompt, red):
            t0 = time.perf_counter()
            try:
                raw = local.draft(SYSTEM, prompt)
            except Exception:
                return
            ask, text = split_reply(red.restore(raw))
            if not text and not ask:
                return
            with lock:
                if race["claude"]:
                    return
                race["local"] = (ask, text)
            log.info("Quick local answer in %.1f s (%s)", time.perf_counter() - t0, local.model)
            self.publish(Suggestion(sid, "ready", text=text, mode=mode, ask=ask, source="local",
                                    reason=reason + f" · quick answer {ON_THIS_COMPUTER}, Claude's is coming"))

        def run():
            try:
                prompt, red = self.build_prompt(mode)
                log.debug("Suggestion prompt:\n%s", prompt)
                if local is not None:
                    threading.Thread(target=run_local, args=(prompt, red), name="suggest-local", daemon=True).start()
                t0 = time.perf_counter()
                model = getattr(getattr(self.claude, "cfg", None), "fast_model", "") if fast else ""
                try:
                    raw = self.claude.complete(SYSTEM, prompt, max_tokens=1200 if model else 2000,
                                               effort="low", model=model or None)
                except Exception as exc:
                    if not model:
                        raise
                    log.warning("Fast model %s failed (%s); using the main model", model, exc)
                    raw = self.claude.complete(SYSTEM, prompt, max_tokens=2000)
                ask, text = split_reply(red.restore(raw))
                with lock:
                    race["claude"] = True
                log.info("Suggestion in %.1f s%s", time.perf_counter() - t0, f" ({model})" if model else "")
                self._last_text = text
                heard = [f"{l.speaker}: {l.text}" for l in self.recent_lines()[-4:]]
                source = "local" if only_local else "claude"
                self.history.append({"id": sid, "mode": mode, "reason": reason, "text": text, "heard": heard,
                                     "at": time.strftime("%H:%M:%S"), "source": source})
                used = f" · used {', '.join(self.last_sources)}" if self.last_sources else ""
                self.publish(Suggestion(sid, "ready", text=text, mode=mode, reason=reason + used, ask=ask,
                                        source=source))
            except Exception as exc:
                from .errors import report
                msg = report(log, exc, context="Suggestion")
                with lock:
                    race["claude"] = True
                    quick = race["local"]
                if quick:      # keep the quick answer rather than wiping it
                    self.history.append({"id": sid, "mode": mode, "reason": reason, "text": quick[1],
                                         "heard": [f"{l.speaker}: {l.text}" for l in self.recent_lines()[-4:]],
                                         "at": time.strftime("%H:%M:%S"), "source": "local"})
                    self.publish(Suggestion(sid, "ready", text=quick[1], mode=mode, ask=quick[0], source="local",
                                            reason=f"{reason} · quick answer {ON_THIS_COMPUTER} (Claude: {msg})"))
                else:
                    self.publish(Suggestion(sid, "error", mode=mode, reason=reason, error=msg))
            finally:
                self._busy = False

        threading.Thread(target=run, name="suggest", daemon=True).start()
