"""Jobs from ClickUp, due dates, the notes library, and to-dos from the wrap-up."""

from datetime import date, datetime
from types import SimpleNamespace

from heylisten.config import ClickUpConfig
from heylisten.core import clickup
from heylisten.core.clickup import ClickUpClient, JobCatalog, code_in, due_group, due_text, working_days_after
from heylisten.core.notelib import all_notes, read_note, related_notes
from heylisten.core.wrapup import TodoList, Todo, parse_wrapup

FOLDERS = {"folders": [
    {"id": "1", "name": "Active", "lists": []},
    {"id": "2", "name": "Acme Medical", "parent_folder": "1", "lists": [
        {"id": "1001", "name": "ACM101 - Lobby Video Wall - Phase 2"},
        {"id": "1002", "name": "ACM102 - Pump Explainer Animation"}]},
    {"id": "3", "name": "Globex Health", "parent_folder": {"id": "1"}, "lists": [
        {"id": "1003", "name": "GLX201 - Valve 360 Animation"}]},
    {"id": "4", "name": "Closed", "lists": []},
    {"id": "5", "name": "Acme Medical", "parent_folder": "4", "lists": [
        {"id": "1004", "name": "ACM099 - Catheter Illustrations Phase 2"}]},
]}


class FakeClient(ClickUpClient):
    def __init__(self):
        super().__init__("pk_test")
        self.posted = []

    def get(self, path, **params):
        if path.endswith("/space"):
            return {"spaces": [{"id": "s1", "name": "PROJECTS"}, {"id": "s2", "name": "MARKETING"}]}
        if path == "/space/s1/folder":
            return FOLDERS
        if path == "/space/s1/list":
            return {"lists": [{"id": "9", "name": "_General Tasks"}]}
        if path == "/user":
            return {"user": {"id": 42, "username": "Alex Kim", "email": "b@example.com"}}
        if path == "/team":
            return {"teams": [{"id": "777", "members": [{"user": {"id": 43, "username": "Jordan Lee"}}]}]}
        if path == "/list/555777/task":      # my personal list: a client and job I made myself
            return {"tasks": [{"id": "mine-client", "name": "Globex Health", "parent": None},
                              {"id": "mine-job", "name": "GLX201 - Valve Updates", "parent": "mine-client"}],
                    "last_page": True}
        raise AssertionError(path)

    def post(self, path, body):
        self.posted.append((path, body))
        if path == "/list/555777/task" and body["name"] in ("Acme Medical", "ACM101 - Lobby Video Wall - Phase 2"):
            self.made = getattr(self, "made", 0) + 1
            return {"id": f"new{self.made}", "url": ""}
        return {"id": "abc", "url": "https://app.clickup.com/t/abc"}


def test_jobs_from_nested_client_folders():
    jobs = FakeClient().jobs("777", "projects")
    by = {j.code: j for j in jobs}
    assert set(by) == {"ACM101", "ACM102", "GLX201", "ACM099"}      # "_General Tasks" is not a job
    assert by["ACM101"].client == "Acme Medical" and not by["ACM101"].closed
    assert by["ACM101"].title == "Lobby Video Wall - Phase 2"
    assert by["ACM099"].closed and by["ACM099"].client == "Acme Medical"
    assert by["GLX201"].client == "Globex Health"
    assert jobs[-1].code == "ACM099"                                 # closed jobs last


def make_catalog(tmp_path, monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(JobCatalog, "token", staticmethod(lambda: "pk_test"))
    monkeypatch.setattr(JobCatalog, "client", lambda self: fake)
    cat = JobCatalog(ClickUpConfig(), tmp_path)
    assert "3 open jobs" in cat.sync()
    return cat, fake


def test_catalog_finds_jobs_and_clients(tmp_path, monkeypatch):
    cat, _ = make_catalog(tmp_path, monkeypatch)
    assert code_in("Jordan / acm101 phase 2 sync") == "ACM101"
    assert code_in("ACM-102 review") == "ACM102"
    assert cat.find("ACM101 Phase 2 Animation VFX").code == "ACM101"   # what was typed after the call
    assert cat.client_of("ACM101") == "Acme Medical"
    assert cat.client_of("ACM301 new thing") == "Acme Medical"   # not in ClickUp yet: by its prefix
    assert cat.guess("Pump explainer kickoff", "Acme Medical").code == "ACM102"
    assert cat.guess("Acme Medical weekly sync", "Acme Medical") is None   # the client name alone
    assert cat.guess("Weekly", "Internal", "Globex Health valve video").code == "GLX201"   # names the client
    assert cat.find("ACM101").folder == "ACM101 - Lobby Video Wall - Phase 2"
    again = JobCatalog(ClickUpConfig(), tmp_path)                    # cached for offline use
    assert len(again.jobs) == 4 and again.user["id"] == 42


def test_send_todo_assigns_me_with_due_date(tmp_path, monkeypatch):
    cat, fake = make_catalog(tmp_path, monkeypatch)
    t = Todo(1, "Add a self-collision scale to the particle tool", "Me", True, meeting="Meeting 11-31",
             job="ACM101 Phase 2", due="2026-12-07")
    ok, msg, *_ = clickup.send_todo(cat, t)
    assert not ok and "personal" in msg                  # never into the job's list
    cat.cfg.my_list = "https://app.clickup.com/9011/v/li/555777/123"
    cache = {}
    ok, msg, tid, url = clickup.send_todo(cat, t, cache)
    assert ok and tid == "abc" and "personal" in msg
    made = [(p, b["name"], b.get("parent", "")) for p, b in fake.posted]
    # Client ▸ job ▸ to-do, all in my personal list.
    assert made[-3:] == [("/list/555777/task", "Acme Medical", ""),
                         ("/list/555777/task", "ACM101 - Lobby Video Wall - Phase 2", "new1"),
                         ("/list/555777/task", "Add a self-collision scale to the particle tool", "new2")]
    body = fake.posted[-1][1]
    assert "Job: ACM101 - Lobby Video Wall - Phase 2" in body["description"]
    assert body["assignees"] == [42] and body["due_date"] > 0
    n = len(fake.posted)
    clickup.send_todo(cat, Todo(4, "Second one", "Me", True, job="ACM101"), cache)
    assert len(fake.posted) == n + 1 and fake.posted[-1][1]["parent"] == "new2"   # same client and job reused
    # A job I already made by hand (my own name for it) is used, matched by its code.
    clickup.send_todo(cat, Todo(5, "Fix the logo", "Me", True, job="GLX201"), {})
    assert fake.posted[-1][1] == {**fake.posted[-1][1], "parent": "mine-job"}
    ok, *_ = clickup.send_todo(cat, Todo(3, "Personal errand", "Me", True, job=""), {})
    assert ok and "parent" not in fake.posted[-1][1]                  # no job, no client: top level
    t2 = Todo(2, "Send the cache files", "Jordan Lee", False, job="ACM101")
    clickup.send_todo(cat, t2)
    assert fake.posted[-1][0] == "/list/1001/task"       # someone else's: the job's list
    assert fake.posted[-1][1]["assignees"] == [43]
    assert clickup.list_id("901234567") == "901234567" and clickup.list_id("nope") == ""


def test_due_dates():
    fri = date(2026, 12, 4)
    assert working_days_after(fri, 1) == date(2026, 12, 7)            # Friday + 1 working day = Monday
    assert working_days_after(fri, 1, skip_weekends=False) == date(2026, 12, 5)
    assert due_group("2026-12-03", fri) == "Overdue"
    assert due_group("2026-12-04", fri) == "Today"
    assert due_group("", fri) == "No date"
    assert due_text("2026-12-02", fri) == "2 days late"
    assert due_text("2026-12-05", fri) == "due tomorrow"


def test_wrapup_due_and_owners():
    w = parse_wrapup("""## Summary
- Particle tool for the wire.

## Action items
- [Me] Write down the self-collision scale idea
- [Jordan Lee] Send Alex the cache files (due: 2026-12-08)
- [Alex] Check the bevel settings

## Job
ACM101 video wall""", {"me", "alex"})
    a, b, c = w.todos
    assert a.mine and a.owner == "Me" and a.due == ""
    assert not b.mine and b.owner == "Jordan Lee" and b.due == "2026-12-08" and b.due_said
    assert b.text == "Send Alex the cache files"
    assert c.mine


def test_todolist_keeps_others_separate(tmp_path):
    tl = TodoList(tmp_path / "todos.json")
    tl.add_many([Todo(0, "mine", "Me", True, due="2026-12-09"), Todo(0, "his", "Jordan Lee", False),
                 Todo(0, "sooner", "Me", True, due="2026-12-07")])
    assert [t.text for t in tl.open_mine()] == ["sooner", "mine"]
    assert tl.owners() == ["Jordan Lee"]
    tl.update(tl.open_mine()[0].id, due="2026-12-20", clickup_id="x")
    again = TodoList(tmp_path / "todos.json")
    assert again.open_mine()[-1].clickup_id == "x"


NOTE = """# Phase 2 sync

Friday 04 December 2026 · 11:31–11:56 · Speakers: Alex Kim, Jordan Lee, Speaker 4

**Type:** Internal · **Job:** ACM101 - Lobby Video Wall - Phase 2

**Calendar:** 11:30–12:00 · **Client:** Internal

**Us:** Alex Kim, Jordan Lee

## Summary
- Went through the particle tool for the wire.
- Justin showed the cache setup.

## Action items
- [ ] Write down the self-collision idea
- [ ] Send the cache files _(Jordan Lee)_ · due 2026-12-08

## Transcript

**11:31:52 Alex Kim:** Hello.
"""


def test_notes_library_and_last_time(tmp_path):
    root = tmp_path / "Meeting Notes"
    folder = root / "Acme Medical" / "ACM101 - Lobby Video Wall - Phase 2"
    folder.mkdir(parents=True)
    (folder / "2026-12-04 Phase 2 sync.md").write_text(NOTE, encoding="utf-8")
    (folder / "2026-12-04 Phase 2 sync files").mkdir()
    (folder / "2026-12-04 Phase 2 sync files" / "x.md").write_text("# not a note")
    (root / "_Reference").mkdir()
    (root / "_Reference" / "facts.md").write_text("# not a note")
    notes = all_notes(root)
    assert len(notes) == 1
    n = notes[0]
    assert n.client == "Acme Medical" and n.job.startswith("ACM101")
    assert n.when == datetime(2026, 12, 4, 11, 31)
    assert n.summary[0] == "Went through the particle tool for the wire."
    assert len(n.actions) == 2 and "Speaker 4" not in n.people and "Jordan Lee" in n.people
    assert read_note(n.path, root) is n                                # cached until the file changes

    person = SimpleNamespace(name="Jordan Lee", email="jordan@example.com")
    meeting = SimpleNamespace(title="Jordan / Alex", client="Internal", attendees=[person],
                              start=datetime(2026, 12, 8, 10, 0))
    assert related_notes(notes, meeting, me="Alex") == [n]
    earlier = SimpleNamespace(title="Jordan / Alex", client="Internal", attendees=[person],
                              start=datetime(2026, 12, 1, 10, 0))
    assert related_notes(notes, earlier) == []                         # only meetings before this one
    stranger = SimpleNamespace(title="Globex Health kickoff", client="Globex Health",
                               attendees=[SimpleNamespace(name="Pat Doe", email="")],
                               start=datetime(2026, 12, 8, 10, 0))
    assert related_notes(notes, stranger) == []
