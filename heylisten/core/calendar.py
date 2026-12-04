"""Read today's meetings from Google Calendar (read only).

Two ways to connect, in config.local.toml (never commit these):

1. [calendar] ics_url = "https://calendar.google.com/calendar/ical/.../basic.ics"
   Google Calendar > Settings > your calendar > "Secret address in iCal format".
   Simplest. Some Google Workspace admins turn this address off.

2. [calendar] google_credentials = "C:/path/to/client_secret.json"
   A Google Cloud "Desktop app" OAuth client with the Calendar API enabled. Then run
   `python -m heylisten --connect-google` once to sign in; the token is kept in the data folder.
"""

from __future__ import annotations

import logging
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from ..config import Config
from .meeting import Meeting, Person, detect_client, find_join_url, mark_internal, meeting_type, name_from_email

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/calendar.readonly"]


def _local_naive(dt) -> datetime | None:
    if isinstance(dt, datetime):
        return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
    return None   # all-day event (a date): not a meeting


class IcsCalendar:
    def __init__(self, url: str):
        self.url = url

    def _read(self) -> bytes:
        if self.url.startswith(("http://", "https://", "webcal://")):
            url = "https://" + self.url.split("://", 1)[1] if self.url.startswith("webcal") else self.url
            req = urllib.request.Request(url, headers={"User-Agent": "HeyListen/0.1"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read()
        return Path(self.url).read_bytes()

    def fetch(self, start: datetime, end: datetime) -> list[Meeting]:
        import icalendar
        import recurring_ical_events

        data = self._read()
        if not data.lstrip().startswith(b"BEGIN:VCALENDAR"):
            raise ValueError("Not an iCal calendar (got a web page or something else)")
        cal = icalendar.Calendar.from_ical(data)
        owner = str(cal.get("X-WR-CALNAME", "")).lower()   # Google puts the account email here
        out = []
        for ev in recurring_ical_events.of(cal).between(start.astimezone(), end.astimezone()):
            s, e = _local_naive(ev.get("DTSTART").dt), _local_naive(ev.get("DTEND").dt if ev.get("DTEND") else None)
            if s is None or str(ev.get("STATUS", "")).upper() == "CANCELLED":
                continue
            e = e or s + timedelta(minutes=30)
            people, declined = [], False
            org = ev.get("ORGANIZER")
            org_email = str(org).removeprefix("mailto:").removeprefix("MAILTO:").lower() if org else ""
            raw = ev.get("ATTENDEE") or []
            for a in raw if isinstance(raw, list) else [raw]:
                email = str(a).split(":", 1)[-1].lower()
                name = str(a.params.get("CN", "")) or name_from_email(email)
                if "@" in name:
                    name = name_from_email(name)
                status = str(a.params.get("PARTSTAT", "")).lower()
                if owner and email == owner:
                    declined = status == "declined"
                people.append(Person(name, email, organizer=email == org_email, response=status))
            if org_email and not any(p.email == org_email for p in people):
                cn = str(org.params.get("CN", "")) if hasattr(org, "params") else ""
                people.append(Person(cn or name_from_email(org_email), org_email, organizer=True))
            desc, loc = str(ev.get("DESCRIPTION", "")), str(ev.get("LOCATION", ""))
            out.append(Meeting(
                id=f"{ev.get('UID')}|{s:%Y%m%d%H%M}", title=str(ev.get("SUMMARY", "Meeting")), start=s, end=e,
                description=desc, location=loc, attendees=people, declined=declined,
                join_url=find_join_url(str(ev.get("X-GOOGLE-CONFERENCE", "")), loc, desc),
            ))
        return out


class GoogleCalendar:
    def __init__(self, credentials: str, token_path: Path, calendar_id: str = "primary"):
        self.credentials = credentials
        self.token_path = token_path
        self.calendar_id = calendar_id

    def connected(self) -> bool:
        return self.token_path.exists()

    def _creds(self, interactive: bool = False):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        creds = None
        if self.token_path.exists():
            creds = Credentials.from_authorized_user_file(str(self.token_path), SCOPES)
        if creds and creds.valid:
            return creds
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        elif interactive:
            from google_auth_oauthlib.flow import InstalledAppFlow
            flow = InstalledAppFlow.from_client_secrets_file(self.credentials, SCOPES)
            creds = flow.run_local_server(port=0)   # opens the browser to sign in
        else:
            raise RuntimeError("Google Calendar is not connected; run: python -m heylisten --connect-google")
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(creds.to_json(), encoding="utf-8")
        return creds

    def connect(self) -> None:
        self._creds(interactive=True)

    def fetch(self, start: datetime, end: datetime) -> list[Meeting]:
        from googleapiclient.discovery import build

        service = build("calendar", "v3", credentials=self._creds(), cache_discovery=False)
        items = service.events().list(
            calendarId=self.calendar_id, timeMin=start.astimezone().isoformat(), timeMax=end.astimezone().isoformat(),
            singleEvents=True, orderBy="startTime", maxResults=100,
        ).execute().get("items", [])
        out = []
        for it in items:
            if "dateTime" not in it.get("start", {}) or it.get("status") == "cancelled":
                continue
            s = _local_naive(datetime.fromisoformat(it["start"]["dateTime"]))
            e = _local_naive(datetime.fromisoformat(it["end"]["dateTime"]))
            people, declined = [], False
            for a in it.get("attendees", []):
                email = a.get("email", "").lower()
                if a.get("resource"):
                    continue   # meeting rooms
                if a.get("self"):
                    declined = a.get("responseStatus") == "declined"
                people.append(Person(a.get("displayName") or name_from_email(email), email,
                                     organizer=bool(a.get("organizer")), response=a.get("responseStatus", "")))
            entry = [p.get("uri", "") for p in it.get("conferenceData", {}).get("entryPoints", [])
                     if p.get("entryPointType") == "video"]
            out.append(Meeting(
                id=f"{it['id']}", title=it.get("summary", "Meeting"), start=s, end=e,
                description=it.get("description", ""), location=it.get("location", ""), attendees=people,
                declined=declined,
                join_url=it.get("hangoutLink") or (entry[0] if entry else "")
                or find_join_url(it.get("location", ""), it.get("description", "")),
            ))
        return out


class CalendarService:
    def __init__(self, config: Config):
        self.config = config
        cal = config.calendar
        self.source = None
        if cal.google_credentials:
            self.source = GoogleCalendar(cal.google_credentials, config.data_path / "google_token.json", cal.calendar_id)
        elif cal.ics_url:
            self.source = IcsCalendar(cal.ics_url)
        self.status = "Calendar not set up" if self.source is None else "Calendar: not checked yet"
        self.meetings: list[Meeting] = []

    @property
    def configured(self) -> bool:
        return self.source is not None

    def refresh(self, now: datetime | None = None) -> list[Meeting]:
        """Meetings from 2 hours ago until the lookahead, with clients and our people marked."""
        if self.source is None:
            return []
        now = now or datetime.now()
        try:
            meetings = self.source.fetch(now - timedelta(hours=2), now + timedelta(hours=self.config.calendar.lookahead_hours))
        except Exception as exc:
            from .errors import report
            self.status = "Calendar error: " + report(log, exc, "calendar", "Calendar refresh")
            return self.meetings
        for m in meetings:
            mark_internal(m.attendees, self.config.company)
            m.client = detect_client(m.attendees, self.config.clients, self.config.company)
            m.kind = meeting_type(m.title, m.client, self.config.meeting_types)
        self.meetings = sorted((m for m in meetings if not m.declined), key=lambda m: m.start)
        self.status = f"Calendar: {len(self.meetings)} meetings, checked {now:%H:%M}"
        return self.meetings

    def current_or_next(self, now: datetime | None = None, early_min: float = 15) -> Meeting | None:
        """The meeting happening now (or starting within early_min minutes)."""
        now = now or datetime.now()
        for m in self.meetings:
            if m.start - timedelta(minutes=early_min) <= now < m.end:
                return m
        return None

    def upcoming(self, now: datetime | None = None) -> list[Meeting]:
        now = now or datetime.now()
        return [m for m in self.meetings if m.end > now]


def reminder_due(meeting_id: str, minutes_left: float, steps: list[int], reminded: set[tuple[str, str]]) -> str | None:
    """Which reminder to show now, if any: "10", "5", "1" (minutes) or "start".
    Only the closest due reminder fires, so opening the app 3 minutes before a
    meeting does not also fire the 10- and 5-minute ones. Updates `reminded`."""
    steps = sorted({int(s) for s in steps if s > 0}, reverse=True)
    if minutes_left > 0:
        due = [s for s in steps if minutes_left <= s]
        if not due:
            return None
        r = min(due)
        if (meeting_id, str(r)) in reminded:
            return None
        reminded.update((meeting_id, str(s)) for s in steps if s >= r)
        return str(r)
    if -5 <= minutes_left <= 0 and (meeting_id, "start") not in reminded:
        reminded.add((meeting_id, "start"))
        reminded.update((meeting_id, str(s)) for s in steps)
        return "start"
    return None
