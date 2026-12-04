"""Remove identifying details before any transcript text goes to a cloud API.

- Known people (speaker names) become "Person A", "Person B", ... and can be put
  back into the reply locally, so Claude never sees real names.
- Other capitalized words that look like names become [NAME].
- Dates of birth and other dates, ID / record / phone numbers, emails, and
  street addresses become [DATE], [ID], [PHONE], [EMAIL], [ADDRESS].

This is a best-effort filter, not a guarantee: keep cloud use to what you would
be comfortable sharing, or turn it off with [cloud] enabled = false.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

MONTHS = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"

_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[EMAIL]"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[ID]"),                                   # SSN
    (re.compile(r"(?<!\w)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}\b"), "[PHONE]"),
    (re.compile(r"\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b"), "[DATE]"),
    (re.compile(rf"\b{MONTHS}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:19|20)\d{{2}}\b"), "[DATE]"),
    (re.compile(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{MONTHS},?\s+(?:19|20)\d{{2}}\b"), "[DATE]"),
    (re.compile(r"\b(born|DOB|date of birth)(\W+(?:in|on|is)?\s*)((?:19|20)\d{2})\b", re.I), r"\1\2[DATE]"),
    (re.compile(r"\b\d+\s+(?:[A-Z][a-z]+\s){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Drive|Dr|Lane|Ln|Boulevard|Blvd|Court|Ct|Way)\b\.?"), "[ADDRESS]"),
    (re.compile(r"\b(?:MRN|record|account|ID|member|policy)\s*(?:number|no\.?|#)?\s*[:#]?\s*[A-Z0-9-]{4,}\b", re.I), "[ID]"),
    (re.compile(r"\b[A-Z]{0,3}\d[\d-]{4,}[A-Z0-9]*\b"), "[ID]"),                         # long numbers
]

TITLES = r"(?:Dr|Mr|Mrs|Ms|Miss|Nurse|Doctor|Prof)\.?"

# Capitalized words that are fine to send (not names).
SAFE_CAPS = {
    "I", "I'm", "I'll", "I've", "I'd", "OK", "Okay", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday", "Sunday", "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December", "English", "Spanish", "Medicare", "Medicaid",
    "Zoom", "Teams", "Me", "Person", "COVID",
}


@dataclass
class Redaction:
    text: str
    people: dict[str, str] = field(default_factory=dict)   # placeholder -> real name

    def restore(self, reply: str) -> str:
        """Put real names back into a reply (locally)."""
        for placeholder, name in sorted(self.people.items(), key=lambda kv: -len(kv[0])):
            reply = reply.replace(placeholder, name)
        return reply


def _is_common_word(word: str) -> bool:
    try:
        from wordfreq import zipf_frequency
    except ImportError:
        return False
    return zipf_frequency(word.lower(), "en") >= 3.5


class Redactor:
    def __init__(self, keep_terms: Iterable[str] = ()):
        """keep_terms: words never treated as names (glossary terms like "Foley")."""
        self.keep = {t.lower() for t in keep_terms}
        self.people: dict[str, str] = {}   # first name (lowercase) -> placeholder (stable for a meeting)

    def person(self, name: str) -> str:
        """Stable placeholder per person; "Jaymi" and "Jaymi Lopez" are the same person."""
        key = name.split()[0].lower() if name.split() else name.lower()
        if key not in self.people:
            letter = chr(ord("A") + len(self.people) % 26)
            self.people[key] = f"Person {letter}"
        return self.people[key]

    @staticmethod
    def is_me(name: str, me: str) -> bool:
        return bool(me and name.split() and me.split()
                    and name.split()[0].lower() == me.split()[0].lower())

    def redact(self, text: str, names: Iterable[str] = (), me: str = "") -> Redaction:
        out = text
        for pat, repl in _RULES:
            out = pat.sub(repl, out)
        used: dict[str, str] = {}
        # Known people, longest names first ("Jaymi Lopez" before "Jaymi").
        for name in sorted({n for n in names if n}, key=len, reverse=True):
            placeholder = "Me" if self.is_me(name, me) else self.person(name)
            parts = [name] + ([name.split()[0]] if " " in name else [])
            for part in parts:
                pat = re.compile(rf"\b{re.escape(part)}\b", re.I)   # "Jaymi's" -> "Person A's"
                if pat.search(out):
                    out = pat.sub(placeholder, out)
                    used[placeholder] = name.split()[0]   # put back as the first name, as people speak
        # Titles followed by a surname: "Dr. Patel" -> "Dr. [NAME]".
        out = re.sub(rf"\b({TITLES})\s+[A-Z][a-z'’-]+\b", r"\1 [NAME]", out)

        def looks_like_name(word: str) -> bool:
            return not (word in SAFE_CAPS or word.lower() in self.keep or word.isupper()
                        or word in ("Person", "Me", "NAME") or _is_common_word(word))

        # Capitalized words mid-sentence that are not common words: probably names.
        out = re.sub(r"(?<=[^.!?\s])(?<!Person)(\s+)([A-Z][a-z'’-]+)\b",
                     lambda m: m.group(1) + ("[NAME]" if looks_like_name(m.group(2)) else m.group(2)), out)
        # A rare capitalized word starting a sentence and followed by a comma: "Sam, can you..."
        out = re.sub(r"(^|[.!?]\s+)([A-Z][a-z'’-]+)(?=,)",
                     lambda m: m.group(1) + ("[NAME]" if looks_like_name(m.group(2)) else m.group(2)), out)
        return Redaction(out, used)
