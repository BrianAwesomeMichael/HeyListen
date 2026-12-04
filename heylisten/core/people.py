"""People you meet, remembered between meetings (people.json in the data folder).

Filled from calendar invites (name, email, client) and from naming voices. Used
to spell names right (Whisper hints), to offer names when you click a voice, and
to turn a first name heard in the meeting ("I'm Jaymi") into the full attendee.
"""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .meeting import Meeting, Person


@dataclass
class Contact:
    name: str
    email: str = ""
    client: str = ""
    internal: bool = False
    meetings: int = 0
    last_seen: str = ""
    aliases: list[str] = field(default_factory=list)   # other spellings, e.g. what Whisper heard


class PeopleBook:
    def __init__(self, path: Path):
        self.path = path
        self.people: dict[str, Contact] = {}   # key: email, or "name:<name>" when no email
        self._lock = threading.Lock()
        if path.exists():
            for key, c in json.loads(path.read_text(encoding="utf-8")).get("people", {}).items():
                self.people[key] = Contact(**c)

    @staticmethod
    def key(email: str, name: str) -> str:
        return email.lower() if email else f"name:{name.lower()}"

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"people": {k: asdict(c) for k, c in self.people.items()}}, indent=1),
                           encoding="utf-8")
            tmp.replace(self.path)

    def add_meeting(self, meeting: Meeting) -> None:
        stamp = f"{meeting.start:%Y-%m-%d}"
        with self._lock:
            for p in meeting.attendees:
                if not p.name:
                    continue
                k = self.key(p.email, p.name)
                c = self.people.get(k) or Contact(p.name, p.email)
                c.name = p.name or c.name
                c.internal = p.internal
                if not p.internal and meeting.client not in ("Internal", "Unsorted", "Other"):
                    c.client = meeting.client
                if c.last_seen != stamp:
                    c.meetings += 1
                c.last_seen = stamp
                self.people[k] = c
        self.save()

    def remember_name(self, name: str, heard_as: str = "") -> None:
        """A voice was named; make sure the person exists, and note other spellings."""
        with self._lock:
            c = self.find(name)
            if c is None:
                c = Contact(name, last_seen=f"{datetime.now():%Y-%m-%d}")
                self.people[self.key("", name)] = c
            if heard_as and heard_as.lower() != name.lower() and heard_as not in c.aliases:
                c.aliases.append(heard_as)
        self.save()

    def find(self, name: str) -> Contact | None:
        low = name.lower().strip()
        for c in self.people.values():
            if c.name.lower() == low or low in (a.lower() for a in c.aliases):
                return c
        return None

    def names(self, client: str = "") -> list[str]:
        """Everyone, the given client's people first."""
        with self._lock:
            people = sorted(self.people.values(), key=lambda c: (c.client != client, -c.meetings, c.name))
        return [c.name for c in people]


def resolve_name(heard: str, attendees: list[Person], book: PeopleBook | None = None) -> str:
    """Turn a heard name into a full name: "Jaymi" or "Jamie" -> "Jaymi Lopez" when
    exactly one attendee matches by first name (or a known spelling)."""
    low = heard.lower().strip()
    if not low:
        return heard
    matches = [p for p in attendees if p.name.lower() == low or p.first_name.lower() == low]
    if len(matches) == 1:
        return matches[0].name
    # Today's attendees come first: same-sounding first names (Jamie / Jaymi / Jaime).
    keyed = [p for p in attendees if _sound(p.first_name) == _sound(heard.split()[0])]
    if len(keyed) == 1:
        return keyed[0].name
    if book is not None:
        c = book.find(heard)
        if c is not None:
            return c.name
    return heard


def _sound(word: str) -> str:
    """A very small sound-alike key: drop vowels/h/w/y after the first letter, merge repeats."""
    w = word.lower()
    if not w:
        return ""
    out = w[0]
    for ch in w[1:]:
        if ch in "aeiouyhw":
            continue
        if ch != out[-1]:
            out += ch
    return out
