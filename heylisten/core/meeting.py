"""A meeting from the calendar: title, time, attendees, agenda, client."""

from __future__ import annotations

import html
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from ..config import ClientConfig, CompanyConfig

JOIN_LINK = re.compile(r"https://(?:[\w-]+\.)?(?:zoom\.us/j|meet\.google\.com|teams\.microsoft\.com/l/meetup-join|"
                       r"teams\.live\.com/meet|[\w-]+\.webex\.com)[^\s\"'<>)]*")


@dataclass
class Person:
    name: str
    email: str = ""
    internal: bool = False      # one of us (company domain)
    organizer: bool = False
    response: str = ""          # accepted | declined | tentative | needsAction

    @property
    def domain(self) -> str:
        return self.email.rsplit("@", 1)[-1].lower() if "@" in self.email else ""

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name else ""


@dataclass
class Meeting:
    id: str
    title: str
    start: datetime
    end: datetime
    description: str = ""
    location: str = ""
    attendees: list[Person] = field(default_factory=list)
    join_url: str = ""
    client: str = ""            # folder / display name, e.g. "Boston"
    declined: bool = False      # you declined it
    kind: str = ""              # meeting type from the title: Discovery, Kickoff, Huddle, ...

    @property
    def agenda(self) -> list[str]:
        return parse_agenda(self.description)

    @property
    def external(self) -> list[Person]:
        return [p for p in self.attendees if not p.internal]

    @property
    def internal(self) -> list[Person]:
        return [p for p in self.attendees if p.internal]

    def when(self) -> str:
        return f"{self.start:%H:%M}–{self.end:%H:%M}"

    def names(self) -> list[str]:
        return [p.name for p in self.attendees if p.name]


DEFAULT_TYPES: dict[str, list[str]] = {
    "Discovery": ["discovery", "intake", "needs assessment"],
    "Kickoff": ["kickoff", "kick-off", "kick off"],
    "Review": ["review", "feedback", "walkthrough", "walk-through", "presentation", "approval", "demo"],
    "Planning": ["planning", "roadmap", "strategy", "scoping", "estimate", "proposal"],
    "Huddle": ["huddle", "standup", "stand-up", "daily", "check-in", "check in"],
}


def meeting_type(title: str, client: str = "", types: dict[str, list[str]] | None = None) -> str:
    """The kind of meeting from its title ("Boston discovery call" -> Discovery). Without a
    keyword: Client meeting if a client is on it, otherwise Internal."""
    low = f" {title.lower()} "
    for name, words in (types or DEFAULT_TYPES).items():
        if any(re.search(rf"(?<![a-z]){re.escape(w.lower())}(?![a-z])", low) for w in words):
            return name
    return "Client meeting" if client and client not in ("Internal", "Unsorted", "Other") else "Internal"


def type_names(types: dict[str, list[str]] | None = None) -> list[str]:
    return list((types or DEFAULT_TYPES).keys()) + ["Client meeting", "Internal"]


def html_to_text(text: str) -> str:
    """Google Calendar descriptions are often HTML."""
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", text)
    text = re.sub(r"(?i)<li[^>]*>", "\n- ", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


_NOISE = re.compile(r"(?i)(join (zoom|with google meet|microsoft teams|on your computer)|meeting id|passcode|"
                    r"dial[- ]in|one tap mobile|https?://|^-{3,}|^_{3,}|invitation from google|"
                    r"learn more about|reply for|forwarding this|^\+?\d[\d\s,#*-]{7,}$)")


def parse_agenda(description: str, limit: int = 12) -> list[str]:
    """Agenda items from an event description: bullet or numbered lines if there
    are any, otherwise short plain lines. Join-call boilerplate is skipped."""
    lines = [l.strip() for l in html_to_text(description or "").splitlines()]
    lines = [l for l in lines if l and not _NOISE.search(l)]
    bullet = re.compile(r"^(?:[-*•·▪◦]|\d{1,2}[.)]|[a-z][.)])\s+")
    items = [bullet.sub("", l) for l in lines if bullet.match(l)]
    if not items:
        items = [l for l in lines if len(l) <= 90 and not l.lower().startswith("agenda")]
    return [i.strip(" :") for i in items if i.strip(" :")][:limit]


def find_join_url(*texts: str) -> str:
    for t in texts:
        m = JOIN_LINK.search(t or "")
        if m:
            return m.group(0)
    return ""


def _folder_from_domain(domain: str) -> str:
    """"acme-health.com" -> "Acme Health"."""
    name = domain.split(".")[-2] if domain.count(".") >= 1 else domain
    return " ".join(w.capitalize() for w in re.split(r"[-_]", name) if w) or domain


PERSONAL_DOMAINS = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
                    "me.com", "aol.com", "live.com", "msn.com", "proton.me", "protonmail.com"}


def detect_client(attendees: list[Person], clients: list[ClientConfig], company: CompanyConfig) -> str:
    """Which client a meeting is with, from the attendees' email domains.
    Our own domains never count. Configured clients win; otherwise the most
    common outside work domain becomes the folder name."""
    ours = {d.lower() for d in company.domains}
    domains = [p.domain for p in attendees if p.domain and p.domain not in ours]
    if not domains:
        return "Internal" if attendees else "Unsorted"
    for client in clients:
        wanted = {d.lower() for d in client.domains}
        if any(d in wanted or any(d.endswith("." + w) for w in wanted) for d in domains):
            return client.folder or client.name
    work = [d for d in domains if d not in PERSONAL_DOMAINS]
    if not work:
        return "Other"
    return _folder_from_domain(Counter(work).most_common(1)[0][0])


def mark_internal(attendees: list[Person], company: CompanyConfig) -> None:
    ours = {d.lower() for d in company.domains}
    for p in attendees:
        p.internal = p.domain in ours or any(p.domain.endswith("." + d) for d in ours)


def name_from_email(email: str) -> str:
    """"jaymi.lopez@bsci.com" -> "Jaymi Lopez"."""
    local = email.split("@", 1)[0]
    parts = [p for p in re.split(r"[._-]+", local) if p and not p.isdigit()]
    return " ".join(p.capitalize() for p in parts) or email
