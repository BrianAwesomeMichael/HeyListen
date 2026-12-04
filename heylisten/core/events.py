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


Event = Caption | Status | SpeakerUpdate
