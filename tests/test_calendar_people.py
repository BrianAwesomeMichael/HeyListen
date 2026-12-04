from datetime import datetime, timedelta

from icalendar import Calendar, Event, vCalAddress, vText

from heylisten.config import ClientConfig, CompanyConfig, Config
from heylisten.core.calendar import CalendarService, reminder_due
from heylisten.core.knowledge import Knowledge, chunk
from heylisten.core.meeting import Person, detect_client, find_join_url, mark_internal, name_from_email, parse_agenda
from heylisten.core.notes import NotesWriter
from heylisten.core.people import PeopleBook, resolve_name

US = CompanyConfig()
CLIENTS = [ClientConfig("Boston", ["bsci.com", "bostonscientific.com"]), ClientConfig("Abbott", ["abbott.com"])]


def people(*emails):
    ps = [Person(name_from_email(e), e) for e in emails]
    mark_internal(ps, US)
    return ps


def test_client_detection():
    assert detect_client(people("a@gomeditech.com", "j@bsci.com"), CLIENTS, US) == "Boston"
    assert detect_client(people("a@gomeditech.com", "j@eu.bostonscientific.com"), CLIENTS, US) == "Boston"
    assert detect_client(people("p@abbott.com"), CLIENTS, US) == "Abbott"
    assert detect_client(people("a@gomeditech.com", "b@gomeditech.com"), CLIENTS, US) == "Internal"
    assert detect_client(people("x@acme-health.com", "y@gmail.com"), CLIENTS, US) == "Acme Health"
    assert detect_client(people("y@gmail.com"), CLIENTS, US) == "Other"
    assert detect_client([], CLIENTS, US) == "Unsorted"


def test_us_is_never_a_client_and_is_marked_internal():
    ps = people("alex@gomeditech.com", "j@bsci.com")
    assert ps[0].internal and not ps[1].internal


def test_agenda_from_html_and_numbers():
    html = ("<b>Agenda</b><br><ul><li>Kidney labs</li><li>Med plan &amp; dosing</li></ul>"
            "Join Zoom Meeting<br>https://zoom.us/j/1<br>Meeting ID: 123 456 789")
    assert parse_agenda(html) == ["Kidney labs", "Med plan & dosing"]
    assert parse_agenda("1. Sensors\n2) Export\n3. Q&A") == ["Sensors", "Export", "Q&A"]
    assert parse_agenda("Quick sync on the pilot\nhttps://meet.google.com/abc") == ["Quick sync on the pilot"]


def test_join_url_and_names():
    assert find_join_url("Join: https://zoom.us/j/99?pwd=x now") == "https://zoom.us/j/99?pwd=x"
    assert name_from_email("jaymi.lopez@bsci.com") == "Jaymi Lopez"


def _ics(tmp_path, start):
    cal = Calendar()
    cal.add("prodid", "-//t//"); cal.add("version", "2.0"); cal.add("X-WR-CALNAME", "me@gomeditech.com")

    def add(uid, title, s, attendees, desc=""):
        e = Event()
        e.add("uid", uid); e.add("summary", title); e.add("dtstart", s); e.add("dtend", s + timedelta(minutes=30))
        e.add("description", desc)
        for email, name, status in attendees:
            a = vCalAddress(f"mailto:{email}")
            a.params["CN"] = vText(name); a.params["PARTSTAT"] = vText(status)
            e.add("attendee", a)
        cal.add_component(e)

    add("b", "Boston sync", start, [("me@gomeditech.com", "Me Us", "ACCEPTED"), ("j@bsci.com", "Jaymi Lopez", "ACCEPTED")],
        "- Labs\n- Plan")
    add("d", "Declined", start + timedelta(hours=1), [("me@gomeditech.com", "Me Us", "DECLINED"),
                                                      ("p@abbott.com", "Pat", "ACCEPTED")])
    path = tmp_path / "cal.ics"
    path.write_bytes(cal.to_ical())
    return path


def test_ics_calendar(tmp_path):
    now = datetime.now().replace(second=0, microsecond=0)
    cfg = Config()
    cfg.clients = CLIENTS
    cfg.calendar.ics_url = str(_ics(tmp_path, now.astimezone() + timedelta(minutes=10)))
    svc = CalendarService(cfg)
    meetings = svc.refresh(now)
    assert [m.title for m in meetings] == ["Boston sync"]           # declined one hidden
    m = meetings[0]
    assert m.client == "Boston" and m.agenda == ["Labs", "Plan"]
    assert [p.name for p in m.external] == ["Jaymi Lopez"]
    assert svc.current_or_next(now) is m


def test_reminders_10_5_1_and_start():
    seen: set = set()
    steps = [10, 5, 1]
    assert reminder_due("m", 12, steps, seen) is None
    assert reminder_due("m", 9.8, steps, seen) == "10"
    assert reminder_due("m", 9.0, steps, seen) is None              # only once
    assert reminder_due("m", 4.9, steps, seen) == "5"
    assert reminder_due("m", 0.9, steps, seen) == "1"
    assert reminder_due("m", -0.2, steps, seen) == "start"
    assert reminder_due("m", -1, steps, seen) is None


def test_late_start_fires_only_the_closest_reminder():
    seen: set = set()
    assert reminder_due("m", 3, [10, 5, 1], seen) == "5"
    assert reminder_due("m", 2.5, [10, 5, 1], seen) is None
    assert reminder_due("m", 0.5, [10, 5, 1], seen) == "1"


def test_people_book_and_name_resolution(tmp_path):
    from heylisten.core.meeting import Meeting

    attendees = [Person("Jaymi Lopez", "jaymi.lopez@bsci.com"), Person("Sam Patel", "sam.patel@bsci.com"),
                 Person("Alex Kim", "alex@gomeditech.com", internal=True)]
    m = Meeting("1", "Sync", datetime(2026, 12, 4, 10), datetime(2026, 12, 4, 10, 45), attendees=attendees,
                client="Boston")
    book = PeopleBook(tmp_path / "people.json")
    book.add_meeting(m)
    book2 = PeopleBook(tmp_path / "people.json")
    assert book2.people["jaymi.lopez@bsci.com"].client == "Boston"
    assert book2.people["alex@gomeditech.com"].internal
    assert book2.people["alex@gomeditech.com"].client == ""          # us: never filed under a client
    assert book2.names("Boston")[:2] == ["Jaymi Lopez", "Sam Patel"]

    assert resolve_name("Jaymi", attendees) == "Jaymi Lopez"
    assert resolve_name("Jamie", attendees) == "Jaymi Lopez"          # sounds alike
    assert resolve_name("Sam", attendees) == "Sam Patel"
    assert resolve_name("Morgan", attendees) == "Morgan"


def test_notes_go_to_client_folder_with_agenda(tmp_path):
    from heylisten.core.events import Caption
    from heylisten.core.meeting import Meeting

    m = Meeting("1", "Boston sync", datetime(2026, 12, 4, 10), datetime(2026, 12, 4, 10, 45),
                description="- Labs\n- Plan", client="Boston",
                attendees=[Person("Jaymi Lopez", "j@bsci.com"), Person("Alex Kim", "a@gomeditech.com", internal=True)])
    w = NotesWriter(tmp_path / "Boston", m.title, m.start, meeting=m)
    w(Caption(id=1, text="Hello.", final=True, source="system", start_s=1, end_s=2))
    w.close()
    text = w.path.read_text(encoding="utf-8")
    assert w.path.parent.name == "Boston"
    assert "**Client:** Boston" in text and "Jaymi Lopez (j@bsci.com)" in text and "**Us:** Alex Kim" in text
    assert "## Agenda" in text and "- Labs" in text


def test_knowledge_search(tmp_path):
    ref = tmp_path / "_Reference"
    ref.mkdir()
    (ref / "pricing.md").write_text("Our pilot pricing is $2 per patient per month for the first 90 days.\n\n"
                                    "Renewals are annual.", encoding="utf-8")
    (ref / "kidney.txt").write_text("When eGFR drops below 30, metformin is usually stopped. Repeat labs in 2 weeks.",
                                    encoding="utf-8")
    k = Knowledge([ref, tmp_path / "missing"])
    hits = k.search("her eGFR dropped, should we stop metformin?")
    assert hits and hits[0].source == "kidney.txt"
    assert k.search("what does the pilot cost per patient")[0].source == "pricing.md"
    assert k.search("") == []


def test_chunking_keeps_paragraphs():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 50 for i in range(10))
    pieces = chunk(text, 900)
    assert all(len(p) <= 1000 for p in pieces) and len(pieces) >= 3
