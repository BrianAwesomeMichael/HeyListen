"""Things you could say, while others are talking: so you take part, not just answer.

- In the first minutes: small talk that fits the day, the season and the people.
- When you've been quiet a while: a question to ask or something to add, from what's
  being discussed and the agenda.
- On demand: "Give me an idea" / "Small talk".

Runs on the local model (on this PC: free, fast, nothing leaves the PC). Without one,
the buttons ask Claude (redacted, like a reply you ask for); the automatic ones use
Claude only if [suggestions] ideas_cloud is on.
"""

from __future__ import annotations

import itertools
import logging
import re
import threading
import time
from datetime import datetime
from typing import Callable

from .events import Ideas
from ..osnames import GPU_NAME, ON_THIS_COMPUTER

log = logging.getLogger(__name__)

SYSTEM = """You help the user, "Me", take an active part in a live work meeting at {company}, a design, \
3D, motion graphics and video studio for medical device companies. Me is good at the work but finds it \
hard to jump in, and finds small talk hard.

Give {n} short things Me could say right now, one per line, each starting with:
ASK: a good question to ask the others
ADD: a useful point, idea or check-in Me could contribute
CHAT: friendly small talk

Rules: natural spoken English, under 18 words each, specific to what was just said or the agenda (not \
generic). Never invent facts, numbers or promises. Small talk stays light and work-safe: the day, the \
weekend, the season, travel, the project; nothing about health, politics, religion or anyone's personal life \
unless they brought it up. Only the lines, nothing else."""

KINDS = {"ASK": "Ask", "ADD": "Add", "CHAT": "Small talk"}


def season_hint(now: datetime) -> str:
    m, d = now.month, now.day
    hints = []
    if now.weekday() == 4:
        hints.append("it's Friday (weekend plans)")
    elif now.weekday() == 0:
        hints.append("it's Monday (how was the weekend)")
    if m == 12 and d <= 26:
        hints.append("the holidays are coming")
    elif m == 1 and d <= 10:
        hints.append("the new year just started")
    elif m == 11 and 20 <= d <= 30:
        hints.append("Thanksgiving week")
    elif m in (6, 7, 8):
        hints.append("summer (vacations)")
    return "; ".join(hints)


def parse_ideas(text: str, limit: int = 3) -> list[tuple[str, str]]:
    out = []
    for line in text.splitlines():
        m = re.match(r"^\s*[-*\d.)]*\s*\**(ASK|ADD|CHAT)\**\s*[:\-]\s*(.+)$", line.strip(), re.I)
        if m:
            said = m.group(2).strip().strip('"').strip()
            if said:
                out.append((KINDS[m.group(1).upper()], said))
    return out[:limit]


class IdeaCoach:
    def __init__(self, cfg, publish: Callable[[Ideas], None], local=None, claude=None, company: str = "GoMeditech",
                 redact: Callable[[str], str] = lambda t: t):
        self.cfg = cfg                       # SuggestConfig
        self.publish = publish
        self.local = local                   # LocalModel
        self.claude = claude
        self.company = company
        self.redact = redact                 # names and details out, for the Claude fallback only
        self.meeting = None
        self.feedback = None                 # SuggestionFeedback: ideas you liked / didn't
        self.lines: list[tuple[float, str, str, bool]] = []    # (monotonic time, speaker, text, is me)
        self.started = time.monotonic()
        self.last_me = time.monotonic()
        self.last_idea = 0.0
        self.small_talk_done = False
        self._busy = False
        self._ids = itertools.count(1)

    @property
    def available(self) -> bool:
        """Automatic ideas: the local model, or Claude only if ideas_cloud is on."""
        return self._can(asked=False)

    def _can(self, asked: bool) -> bool:
        if not self.cfg.ideas:
            return False
        if self.local is not None and getattr(self.local, "usable", False):
            return True
        # A button you pressed may use Claude, like a reply you ask for.
        return bool((asked or self.cfg.ideas_cloud) and self.claude is not None and self.claude.available()[0])

    def on_line(self, speaker: str, text: str, is_me: bool) -> None:
        now = time.monotonic()
        self.lines.append((now, speaker, text, is_me))
        del self.lines[:-60]
        if is_me:
            self.last_me = now
            return
        if not self.available or self._busy:
            return
        others = [l for l in self.lines if not l[3]]
        minutes_in = (now - self.started) / 60
        if not self.small_talk_done and minutes_in <= self.cfg.small_talk_minutes and len(others) >= 2:
            self.small_talk_done = True
            self.request("small talk", "Meeting's starting: something to chat about")
            return
        quiet = now - self.last_me
        if quiet >= self.cfg.quiet_s and now - self.last_idea >= self.cfg.ideas_every_s and len(others) >= 3:
            mins = int(quiet // 60)
            self.request("join in", f"You've been quiet {mins} min" if mins else "Something you could add")

    def request(self, kind: str = "join in", reason: str = "Asked by you", asked: bool | None = None) -> None:
        if asked is None:
            asked = reason == "Asked by you"
        if self._busy or not self._can(asked):
            if not self._can(asked) and asked:
                why = self.claude.available()[1] if self.claude is not None else "Not signed in to Claude"
                self.publish(Ideas(next(self._ids), [], reason, f"Ideas need Claude or a local model: {why}."))
            return
        self._busy = True
        self.last_idea = time.monotonic()
        iid = next(self._ids)

        def run():
            try:
                prompt = self.prompt(kind)
                system = SYSTEM.format(company=self.company, n=2 if kind == "join in" else 3)
                t0 = time.perf_counter()
                if self.local is not None and getattr(self.local, "usable", False):
                    raw, where = self.local.draft(system, prompt, timeout=30), "local"
                else:
                    raw, where = self.claude.complete(system, self.redact(prompt), max_tokens=600, effort="low"), "claude"
                ideas = parse_ideas(raw)
                log.info("Ideas (%s, %s) in %.1f s: %d", kind, where, time.perf_counter() - t0, len(ideas))
                if ideas:
                    self.publish(Ideas(iid, ideas, reason, source=where))
                elif asked:
                    self.publish(Ideas(iid, [], reason, "No ideas this time. Try again in a moment."))
            except Exception as exc:
                log.info("Ideas failed: %s", exc)
                slow = "timed out" in str(exc).lower()
                msg = (f"The model {ON_THIS_COMPUTER} is slow right now (the {GPU_NAME} is busy). Try again in a moment."
                       if slow else f"Couldn't get ideas: {exc}")
                if asked:    # not for the automatic ones
                    self.publish(Ideas(iid, [], reason, msg))
            finally:
                self._busy = False

        threading.Thread(target=run, name="ideas", daemon=True).start()

    def prompt(self, kind: str) -> str:
        now = datetime.now()
        parts = [f"Now: {now:%A %d %B, %H:%M}" + (f" ({season_hint(now)})" if season_hint(now) else "")]
        m = self.meeting
        if m is not None:
            parts.append(f"Meeting: {m.title}" + (f" with {m.client}" if m.client not in ("Internal", "Unsorted", "Other") else ""))
            people = ", ".join(p.name for p in m.attendees if p.name)
            if people:
                parts.append(f"People: {people}")
            if m.agenda:
                parts.append("Agenda:\n" + "\n".join(f"- {a}" for a in m.agenda))
        recent = self.lines[-14:]
        if recent:
            parts.append("Just said (most recent last):\n" +
                         "\n".join(f"{'Me' if me else who}: {text}" for _, who, text, me in recent))
        if self.feedback is not None:
            block = self.feedback.ideas_block()
            if block:
                parts.append(block)
        if kind == "small talk":
            parts.append("The meeting is just starting. Give small talk (CHAT) Me could open with, fitting the day "
                         "and the people, plus one easy ASK to get into the meeting.")
        else:
            parts.append("Me has been quiet. Give ways for Me to join in on what's being discussed now: a sharp "
                         "question (ASK) and something to add or offer (ADD).")
        return "\n\n".join(parts)
