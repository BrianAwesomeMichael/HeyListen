"""Rate my performance: after a meeting, a blunt review of how you did.

Local numbers first (talk share, pace, filler words, questions, longest
stretch), computed on this PC. Then, if Claude is available, the redacted
transcript goes to Claude with those numbers and the goals from your last few
reviews, so it can say whether you did what you were told. Reviews are kept in
coaching.json in the private data folder (not in Dropbox).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .redact import Redaction, Redactor

log = logging.getLogger(__name__)

FILLERS = ["um", "uh", "erm", "you know", "i mean", "basically", "actually", "literally", "honestly"]
HEDGES = ["i think", "i guess", "maybe", "probably", "sort of", "kind of", "just", "sorry", "i feel like",
          "hopefully"]
MONOLOGUE_GAP_S = 3.0      # your lines closer than this count as one stretch of talking
MAX_TRANSCRIPT_CHARS = 60_000

SYSTEM = """You are a demanding executive speaking coach. You review how "Me" performed in a work meeting \
(often a medtech or healthcare client meeting). Me asked for this and said: do not be kind. So: no \
compliments to soften the blow, no "great job overall", no hedging. Be specific, be direct, and quote Me's \
actual words as evidence. A coach who flatters is useless; push Me to get better.

Judge Me on: getting to the point (clarity, concision, rambling); driving the meeting (agenda, decisions, \
clear next steps with owners and dates); listening (talk share, interrupting, answering what was actually \
asked); confidence (hedging, apologising, filler); preparation and accuracy; commitments Me made and whether \
they were specific.

The transcript is machine speech recognition: don't blame Me for obvious recognition errors, and it drops \
most "um"s, so the filler count is a floor, not the truth. Other people appear as Person A, Person B or \
Speaker N; [NAME], [DATE], [ID] are removed details. Base everything on the transcript; do not invent events.

Answer in Markdown, exactly in this shape:

Score: N/10 - <one blunt sentence that sums up the meeting for Me>

## Last time you were told
(Only if previous goals are given: for each, "Did it" / "Didn't" / "No chance to", with a quote.)

## What hurt you
- 3 to 5 bullets, worst first, each with a short quote of Me's words.

## What worked
- At most 2 bullets, only if something genuinely did. Leave the section out otherwise.

## Do this next meeting
- Exactly 3 concrete, checkable actions.

## Say it better
Quote Me's weakest moment, then write what Me should have said instead (one or two sentences).

Scoring: 5 is an average professional. 8 or more is rare and has to be earned. Do not inflate."""


@dataclass
class TLine:
    start: float        # seconds from the start of listening
    end: float
    speaker: str        # display name
    text: str
    is_me: bool
    source: str = ""


@dataclass
class Stats:
    minutes: float = 0.0
    my_seconds: float = 0.0
    talk_seconds: float = 0.0        # everyone
    share: float = 0.0               # my share of talking, 0-1
    speakers: int = 0
    my_words: int = 0
    wpm: float = 0.0
    fillers: dict[str, int] = field(default_factory=dict)
    hedges: dict[str, int] = field(default_factory=dict)
    questions: int = 0
    longest_s: float = 0.0
    longest_quote: str = ""
    cut_ins: int = 0                 # times you started while someone else was still talking

    @property
    def filler_total(self) -> int:
        return sum(self.fillers.values())

    @property
    def hedge_total(self) -> int:
        return sum(self.hedges.values())


def _count(phrases: list[str], text: str) -> dict[str, int]:
    low = text.lower()
    out = {}
    for p in phrases:
        n = len(re.findall(rf"(?<![\w']){re.escape(p)}(?![\w'])", low))
        if n:
            out[p] = n
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def compute_stats(lines: list[TLine]) -> Stats:
    s = Stats()
    if not lines:
        return s
    lines = sorted(lines, key=lambda l: l.start)
    s.minutes = max(0.0, (max(l.end for l in lines) - lines[0].start) / 60)
    s.speakers = len({l.speaker for l in lines})
    mine = [l for l in lines if l.is_me]
    s.talk_seconds = sum(max(0.0, l.end - l.start) for l in lines)
    s.my_seconds = sum(max(0.0, l.end - l.start) for l in mine)
    s.share = s.my_seconds / s.talk_seconds if s.talk_seconds else 0.0
    my_text = " ".join(l.text for l in mine)
    s.my_words = len(re.findall(r"[\w']+", my_text))
    s.wpm = s.my_words / (s.my_seconds / 60) if s.my_seconds >= 5 else 0.0
    s.fillers = _count(FILLERS, my_text)
    s.hedges = _count(HEDGES, my_text)
    s.questions = sum(l.text.count("?") for l in mine)
    # Longest stretch: your consecutive lines with no one else in between and short gaps.
    run_start, run_end, run_text = None, None, []
    best = (0.0, "")
    for l in lines:
        if l.is_me and run_end is not None and l.start - run_end <= MONOLOGUE_GAP_S:
            run_end = l.end
            run_text.append(l.text)
        elif l.is_me:
            run_start, run_end, run_text = l.start, l.end, [l.text]
        else:
            run_start, run_end, run_text = None, None, []
        if run_start is not None and run_end - run_start > best[0]:
            best = (run_end - run_start, " ".join(run_text))
    s.longest_s, s.longest_quote = best
    for prev, cur in zip(lines, lines[1:]):
        if cur.is_me and not prev.is_me and cur.start < prev.end - 0.3:
            s.cut_ins += 1
    return s


def stats_lines(s: Stats) -> list[str]:
    """The numbers, as short readable lines (shown in the window and sent to Claude)."""
    out = [f"Meeting length: {s.minutes:.0f} min, {s.speakers} voices",
           f"You talked {s.my_seconds / 60:.1f} min = {s.share:.0%} of all talking"]
    if s.wpm:
        out.append(f"Pace: {s.wpm:.0f} words per minute ({s.my_words} words)")
    out.append(f"Questions you asked: {s.questions}")
    if s.longest_s >= 20:
        out.append(f"Longest stretch without a break: {s.longest_s:.0f} s")
    if s.fillers:
        out.append("Filler: " + ", ".join(f'"{k}" x{v}' for k, v in s.fillers.items()))
    if s.hedges:
        out.append("Hedging: " + ", ".join(f'"{k}" x{v}' for k, v in s.hedges.items()))
    if s.cut_ins:
        out.append(f"Started talking over someone: {s.cut_ins} time(s)")
    return out


def quick_verdict(s: Stats) -> list[str]:
    """Blunt rules of thumb from the numbers alone (works without Claude)."""
    v = []
    per100 = lambda n: 100 * n / s.my_words if s.my_words else 0.0  # noqa: E731
    if s.speakers >= 3 and s.share > 0.55:
        v.append(f"You took {s.share:.0%} of the airtime in a {s.speakers}-person meeting. Talk less, ask more.")
    elif s.speakers >= 2 and s.share > 0.7:
        v.append(f"You talked {s.share:.0%} of the time. That is a lecture, not a conversation.")
    if s.speakers >= 3 and s.share < 0.08 and s.minutes >= 10:
        v.append("You barely spoke. If you had nothing to add, why were you there? Come with one point to make.")
    if s.wpm > 175:
        v.append(f"{s.wpm:.0f} words a minute is rushing. Slow down; pauses make you sound sure.")
    if s.longest_s >= 90:
        v.append(f"You held the floor for {s.longest_s:.0f} seconds straight. Make the point in 30, then stop.")
    if s.questions == 0 and s.my_words >= 80:
        v.append("You did not ask a single question.")
    if per100(s.filler_total) >= 2:
        v.append(f"{s.filler_total} filler words that the transcript caught (it misses most). Cut them.")
    if per100(s.hedge_total) >= 3:
        top = ", ".join(f'"{k}"' for k in list(s.hedges)[:3])
        v.append(f"You hedge constantly ({top}). Say what you think without the padding.")
    if s.cut_ins >= 3:
        v.append(f"You talked over people {s.cut_ins} times. Let them finish.")
    return v


def redact_transcript(lines: list[TLine], redactor: Redactor, names: set[str], me: str) -> tuple[str, Redaction]:
    restore = Redaction("")
    out = []
    for l in sorted(lines, key=lambda l: l.start):
        if l.is_me:
            who = "Me"
        elif l.speaker in names:
            who = redactor.person(l.speaker)
            restore.people[who] = l.speaker.split()[0]
        else:
            who = l.speaker
        red = redactor.redact(l.text, names, me=me)
        restore.people.update(red.people)
        m, sec = divmod(int(max(0.0, l.start)), 60)
        out.append(f"[{m:02d}:{sec:02d}] {who}: {red.text}")
    text = "\n".join(out)
    if len(text) > MAX_TRANSCRIPT_CHARS:   # keep the end; meetings usually end with decisions
        text = "(earlier part left out)\n" + text[-MAX_TRANSCRIPT_CHARS:]
    restore.people.pop("Me", None)
    return text, restore


def parse_score(review: str) -> tuple[float | None, str]:
    m = re.search(r"Score:\s*(\d+(?:\.\d+)?)\s*/\s*10\s*[-—–:]*\s*(.*)", review)
    if not m:
        return None, ""
    return float(m.group(1)), m.group(2).strip()


def parse_goals(review: str) -> list[str]:
    m = re.search(r"##\s*Do this next meeting\s*\n(.*?)(?:\n##\s|\Z)", review, re.S | re.I)
    if not m:
        return []
    return [re.sub(r"^\s*(?:[-*]|\d+[.)])\s*", "", l).strip() for l in m.group(1).splitlines()
            if re.match(r"^\s*(?:[-*]|\d+[.)])\s+", l)]


@dataclass
class Review:
    when: str
    title: str
    client: str = ""
    score: float | None = None
    headline: str = ""
    goals: list[str] = field(default_factory=list)
    stats: list[str] = field(default_factory=list)
    quick: list[str] = field(default_factory=list)
    text: str = ""                  # Claude's review (Markdown); empty if Claude was not used
    error: str = ""
    notes: str = ""                 # the meeting's notes file (it has a "How I did" section)


NOTES_HEADING = "## How I did"


def notes_section(r: Review, counted: bool = True) -> str:
    """The review as a section of the meeting's notes, so you can look back at it with the meeting."""
    score = f"**{r.score:g}/10**" if r.score is not None else "**No score**"
    head = f"{score}: {r.headline}" if r.headline else score
    out = [NOTES_HEADING, "", head, ""]
    if not counted:
        out += ["_Informal meeting: not counted toward your scores and goals._", ""]
    if r.text:
        body = re.sub(r"^\s*Score:[^\n]*\n", "", r.text, count=1).strip()
        body = re.sub(r"(?m)^(#{1,3})\s+", "#### ", body)        # its headings sit under this section
        out += [body, ""]
    elif r.quick:
        out += ["#### Quick verdict (from the numbers)", ""] + [f"- {q}" for q in r.quick] + [""]
    if r.stats:
        out += ["#### The numbers", ""] + [f"- {s}" for s in r.stats] + [""]
    return "\n".join(out).rstrip()


def set_notes_section(md: Path, section: str) -> bool:
    """Add or replace the "How I did" section in a saved notes file (before the screenshots and transcript)."""
    try:
        text = md.read_text(encoding="utf-8")
    except OSError:
        return False
    text = re.sub(r"(?ms)^## How I did\s*$.*?(?=^## (?!#)|\Z)", "", text).rstrip() + "\n"
    if section:
        m = re.search(r"(?m)^## (Screenshots|Transcript|Terms to know)\s*$", text)
        at = m.start() if m else len(text)
        text = text[:at].rstrip() + "\n\n" + section.rstrip() + "\n\n" + text[at:]
    try:
        md.write_text(text, encoding="utf-8")
        return True
    except OSError:
        return False


class CoachHistory:
    def __init__(self, path: Path):
        self.path = path
        self.reviews: list[Review] = []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.reviews = [Review(**{k: v for k, v in r.items() if k in Review.__dataclass_fields__}) for r in raw]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            log.exception("Could not read %s", path)

    def add(self, review: Review) -> None:
        self.reviews.append(review)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps([asdict(r) for r in self.reviews], indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            log.exception("Could not save %s", self.path)

    def clear(self) -> None:
        """Start over (keeps a dated backup next to the file)."""
        if self.path.exists():
            backup = self.path.with_name(f"coaching.backup-{datetime.now():%Y-%m-%d-%H%M}.json")
            try:
                self.path.replace(backup)
            except OSError:
                log.exception("Could not back up %s", self.path)
        self.reviews = []

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps([asdict(r) for r in self.reviews], indent=1, ensure_ascii=False),
                                 encoding="utf-8")
        except OSError:
            log.exception("Could not save %s", self.path)

    def remove(self, review: Review) -> None:
        if review in self.reviews:
            self.reviews.remove(review)
            try:
                self.path.write_text(json.dumps([asdict(r) for r in self.reviews], indent=1, ensure_ascii=False),
                                     encoding="utf-8")
            except OSError:
                log.exception("Could not save %s", self.path)

    def latest(self) -> Review | None:
        return self.reviews[-1] if self.reviews else None

    def recent_goals(self, n: int) -> list[tuple[str, list[str]]]:
        return [(r.when, r.goals) for r in self.reviews[-n:] if r.goals]


def build_prompt(lines: list[TLine], stats: Stats, meeting, history: CoachHistory, n_history: int,
                 redactor: Redactor, names: set[str], me: str) -> tuple[str, Redaction]:
    transcript, restore = redact_transcript(lines, redactor, names, me)
    parts = []
    if meeting is not None:
        title = redactor.redact(meeting.title, names, me=me).text
        client = meeting.client if meeting.client not in ("Internal", "Unsorted", "Other") else ""
        parts.append(f"Meeting: {title}" + (f" (client: {client})" if client else ""))
        if meeting.agenda:
            parts.append("Agenda:\n" + "\n".join(f"- {redactor.redact(a, names, me=me).text}" for a in meeting.agenda))
    parts.append("Measured on Me's lines:\n" + "\n".join(f"- {l}" for l in stats_lines(stats)))
    goals = history.recent_goals(n_history)
    if goals:
        prev = "\n".join(f"- ({when[:10]}) {g}" for when, gs in goals for g in gs)
        parts.append("Goals Me was given after previous meetings (hold Me to them):\n" + prev)
    parts.append(f"Transcript:\n{transcript}")
    parts.append("Review Me's performance.")
    return "\n\n".join(parts), restore


def review_meeting(lines: list[TLine], meeting, claude, history: CoachHistory, cfg, redactor: Redactor,
                   names: set[str], me: str, title: str = "", save: bool = True) -> Review:
    """Blocking: compute the numbers, ask Claude (if available), save to history
    (unless save=False: an informal meeting that should not count)."""
    stats = compute_stats(lines)
    r = Review(when=datetime.now().isoformat(timespec="minutes"),
               title=title or (meeting.title if meeting else "Meeting"),
               client=meeting.client if meeting else "",
               stats=stats_lines(stats), quick=quick_verdict(stats))
    ok, why = claude.available() if claude else (False, "No Claude client")
    if ok:
        try:
            prompt, restore = build_prompt(lines, stats, meeting, history, cfg.history, redactor, names, me)
            log.debug("Coach prompt:\n%s", prompt)
            r.text = restore.restore(claude.complete(SYSTEM, prompt, max_tokens=8000, effort=cfg.effort,
                                                     timeout=180))
            r.score, r.headline = parse_score(r.text)
            r.goals = parse_goals(r.text)
        except Exception as exc:
            from .errors import report
            r.error = report(log, exc, context="Performance review")
    else:
        r.error = why
    if not r.goals:
        r.goals = r.quick[:3]
    if not r.headline and r.quick:
        r.headline = r.quick[0]
    if save:
        history.add(r)
    return r
