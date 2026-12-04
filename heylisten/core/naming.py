"""Guess speaker names from what is said.

- Self-introduction ("Hi, I'm Jaymi", "my name is Jaymi", "this is Dr. Patel"):
  names the voice that said it.
- Addressing ("Hey Jaymi, ...", "What do you think, Jaymi?"): the next
  *different* voice that answers within a few seconds is probably Jaymi.
  That is only a guess until it happens again or the user confirms it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TITLE = r"(?:Dr\.?|Doctor|Mr\.?|Mrs\.?|Ms\.?|Nurse)"
WORD = r"[A-Z][a-z'’\-]+"
NAME = rf"((?:{TITLE}\s+)?{WORD}(?:\s+{WORD})?)"

# Capitalized words that are not names (sentence starters, greetings, days...).
NOT_NAMES = {
    "I", "I'm", "Everyone", "Everybody", "All", "Team", "Guys", "Folks", "There", "Here", "Sir", "Madam",
    "Okay", "Ok", "So", "Well", "Yes", "Yeah", "No", "Thanks", "Thank", "Please", "Sorry", "Sure", "Great",
    "Good", "Right", "Now", "Then", "And", "But", "Also", "Actually", "Just", "Oh", "Um", "Uh", "Hmm",
    "Hey", "Hi", "Hello", "What", "Why", "How", "When", "Where", "Who", "Which", "Can", "Could", "Would",
    "Should", "Do", "Does", "Did", "Is", "Are", "Was", "Will", "Let's", "Let", "It", "It's", "This", "That",
    "You", "We", "They", "He", "She", "My", "Our", "Your", "The", "A", "An", "Morning", "Afternoon",
    "Evening", "Today", "Tomorrow", "Yesterday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday", "Sunday", "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December", "God", "English", "Spanish", "Not", "Going",
}

_INTRO = re.compile(
    rf"(?:\b(?:I'm|I am|[Mm]y name is|[Mm]y name's)\s+{NAME}(?!['’]s)\b"
    rf"|(?:^|[,.!?]\s*)(?:[Tt]his is|[Ii]t's)\s+{NAME}(?=\s*(?:[,.!?]|$|\s+(?:here|speaking|from|with)\b)))"
)
_ADDRESS_START = re.compile(
    rf"^(?:(?i:hey|hi|hello|thanks|thank you|okay|ok|so|and|over to you|go ahead|morning|good morning)[,\s]+){NAME}\b"
)
_ADDRESS_END = re.compile(rf",\s*{NAME}\s*[?.!]?$")
_ADDRESS_LEAD = re.compile(rf"^{NAME},\s")


def _clean(name: str | None) -> str | None:
    if not name:
        return None
    parts = name.split()
    if any(p.endswith(("'s", "’s")) for p in parts):
        return None  # "I'm Jaymi's manager" is about someone else
    # "Jaymi And" -> "Jaymi": drop trailing words that are not names.
    while parts and parts[-1] in NOT_NAMES:
        parts.pop()
    if not parts or parts[0] in NOT_NAMES or (len(parts) == 1 and re.fullmatch(TITLE, parts[0])):
        return None
    return " ".join(parts)


def find_intro(text: str) -> str | None:
    """Name the speaker gives for themselves, if any (only near the start of a line)."""
    m = _INTRO.search(text)
    if not m or m.start() > 40:
        return None
    return _clean(m.group(1) or m.group(2))


def find_address(text: str) -> str | None:
    """Name of the person being spoken to, if any."""
    text = text.strip()
    for rx, need_question in ((_ADDRESS_START, False), (_ADDRESS_END, False), (_ADDRESS_LEAD, True)):
        m = rx.search(text)
        if m and (not need_question or text.endswith("?")):
            name = _clean(m.group(1))
            if name:
                return name
    return None


@dataclass(frozen=True)
class Guess:
    speaker_id: int
    name: str
    confirmed: bool   # True for self-introductions, False for "they answered when addressed"
    reason: str


@dataclass
class _Pending:
    name: str
    by_speaker: int | None
    at_s: float


class NameGuesser:
    def __init__(self, answer_window_s: float = 12.0):
        self.answer_window_s = answer_window_s
        self._pending: _Pending | None = None

    def observe(self, speaker_id: int | None, text: str, at_s: float, own_name: str | None = None) -> list[Guess]:
        """Feed each finished line in order. Returns name guesses to apply."""
        guesses: list[Guess] = []
        intro = find_intro(text)
        if intro and speaker_id is not None:
            guesses.append(Guess(speaker_id, intro, True, f'said "{text}"'))

        # Is this line an answer to someone who was just addressed?
        p = self._pending
        if p and speaker_id is not None and speaker_id != p.by_speaker:
            if at_s - p.at_s <= self.answer_window_s and not intro:
                guesses.append(Guess(speaker_id, p.name, False, f"answered when {p.name} was addressed"))
            self._pending = None
        elif p and at_s - p.at_s > self.answer_window_s:
            self._pending = None

        addressed = find_address(text)
        if addressed and addressed != own_name and addressed != intro:
            self._pending = _Pending(addressed, speaker_id, at_s)
        return guesses
