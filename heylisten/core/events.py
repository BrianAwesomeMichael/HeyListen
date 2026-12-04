"""Events the engine publishes to subscribers (UI, notes writer, ...)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Caption:
    """One utterance. Partial captions are re-sent with the same id as the
    text improves; the last one for an id has final=True."""

    id: int
    text: str
    final: bool
    source: str                   # "mic" for now; "system" when loopback lands
    start_s: float                # seconds since the session started
    end_s: float
    language: str | None = None
    latency_ms: float | None = None   # final only: end of speech -> text ready
    compute_ms: float | None = None   # time spent inside Whisper for this pass
    speaker_id: int | None = None     # None = not identified (too short, or speakers off)
    terms: tuple[tuple[str, str], ...] = ()   # (text as said, glossary key) for terms to know (final only)


@dataclass(frozen=True)
class Term:
    """A term to know was heard, looked up, or marked known / unknown."""

    key: str                  # normalized glossary key, e.g. "egfr"
    term: str                 # display form, e.g. "eGFR"
    definition: str | None
    source: str               # glossary | yours | ollama | claude | wikipedia | "" (not found yet)
    known: bool
    status: str               # found | looking | missing
    seen: int = 1
    hidden: bool = False      # closed with ✕ (for now) or marked "not a term"
    can_retry: bool = False   # a local LLM or Claude can look for another meaning
    liked: bool = False       # 👍 helpful: keep showing it


@dataclass(frozen=True)
class SpeakerUpdate:
    """A voice was heard for the first time, or its name changed. Re-label every
    caption with this speaker_id."""

    speaker_id: int
    label: str                # "Speaker 2"
    name: str | None          # "Jaymi"
    status: str               # unknown | tentative (a guess, shown "Jaymi?") | named
    source: str = ""          # voice (recognized) | intro ("I'm Jaymi") | answered | you

    @property
    def display(self) -> str:
        if self.status == "named":
            return self.name or self.label
        if self.status == "tentative":
            return f"{self.name}?"
        return self.label


@dataclass(frozen=True)
class Status:
    """Engine state for the indicator: loading, listening, stopped or error."""

    state: str
    message: str = ""
    device: str = ""   # e.g. "cuda float16" once the model has loaded
    model: str = ""


@dataclass(frozen=True)
class Suggestion:
    """A draft reply from Claude. Always a draft: you decide what to say."""

    id: int
    status: str               # listening (heard your name) | thinking | ready | error | off
    text: str = ""
    mode: str = "reply"       # reply | shorter | question
    reason: str = ""          # "You were asked a question", "Ctrl+Shift+Space", ...
    error: str = ""
    ask: str = ""             # what they're asking you, in a few words
    heard: str = ""           # the words that set it off (live, before they finished)
    source: str = ""          # local (quick, on this PC) | claude


@dataclass(frozen=True)
class Ideas:
    """Things you could say now (to take part, not just answer): [(kind, text)], kind Ask | Add | Small talk."""

    id: int
    items: list
    reason: str = ""
    error: str = ""
    source: str = ""          # local | claude


@dataclass(frozen=True)
class Notice:
    """Something the user should know about (notes file path, cloud state...)."""

    kind: str                 # notes | cloud | sources
    message: str
    detail: str = ""


Event = Caption | Status | SpeakerUpdate | Term | Suggestion | Notice
