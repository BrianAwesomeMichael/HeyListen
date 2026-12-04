"""My work: tasks assigned to me, and the projects I lead with their next due steps."""

import json
from datetime import date, datetime, timedelta

from heylisten.config import ClickUpConfig
from heylisten.core.clickup import JobCatalog, Job
from heylisten.core.work import Work, due_in, role_of


def ms(days: int) -> str:
    return str(int((datetime.now() + timedelta(days=days)).timestamp() * 1000))


def test_roles_and_due_text():
    assert role_of("05. PM") == "PM" and role_of("06. Lead") == "Lead" and role_of("CD/AD") == "CD/AD"
    assert role_of("Lead Source") == "Lead" and role_of("Company") == "" and role_of("Need by Date") == ""
    d = date(2026, 12, 4)
    assert due_in("2026-12-07", d) == "due in 3 days"
    assert due_in("2026-12-02", d) == "2 days late"
    assert due_in("2026-12-04", d) == "due today"


class FakeC:
    def __init__(self):
        self.calls = []

    def get(self, path, **params):
        self.calls.append((path, params))
        if path == "/team/777/task" and "assignees[]" in params:
            return {"tasks": [{"id": "a1", "name": "ACM101: Lighting pass", "due_date": ms(2), "status": {"status": "open"},
                               "list": {"id": "1001", "name": "ACM101 - Lobby Video Wall"}, "assignees": []}],
                    "last_page": True}
        if path == "/list/1001/field":
            return {"fields": [{"id": "f-pm", "name": "05. PM", "type": "users"},
                               {"id": "f-co", "name": "Company", "type": "drop_down"},
                               {"id": "f-cd", "name": "CD/AD", "type": "users"}]}
        if path == "/team/777/task":
            fid = json.loads(params["custom_fields"])[0]["field_id"]
            if fid == "f-pm":
                return {"tasks": [{"id": "p1", "name": "ACM101 - Lobby Video Wall", "list": {"id": "1001"},
                                   "custom_fields": [{"name": "Project Health", "value": {"name": "Caution"}}]},
                                  {"id": "lead", "name": "Some sales lead", "list": {"id": "9999"}}],
                        "last_page": True}
            return {"tasks": [], "last_page": True}
        if path == "/list/1001/task":
            return {"tasks": [
                {"id": "p1", "name": "ACM101 - Lobby Video Wall", "due_date": None, "list": {"id": "1001"}},
                {"id": "s1", "name": "ACM101: Look Dev", "due_date": ms(3), "status": {"status": "in progress"},
                 "list": {"id": "1001"}, "assignees": [{"username": "Jordan Lee"}]},
                {"id": "s2", "name": "ACM101: Storyboards", "due_date": ms(-2), "status": {"status": "open"},
                 "list": {"id": "1001"}, "assignees": []},
                {"id": "s3", "name": "Brand Guide", "due_date": None, "list": {"id": "1001"}}]}
        raise AssertionError(path)


def test_work_sync(tmp_path):
    cat = JobCatalog(ClickUpConfig(), tmp_path)
    cat.jobs = [Job("1001", "ACM101", "Lobby Video Wall", "Acme Medical")]
    cat.team_id, cat.user = "777", {"id": 42}
    fake = FakeC()
    cat.client = lambda: fake
    w = Work(tmp_path)
    assert "1 tasks, 1 projects" in w.sync(cat)
    b = w.board
    assert b.assigned[0].name == "Lighting pass" and b.assigned[0].job == "ACM101 - Lobby Video Wall"
    p = b.projects[0]
    assert p.code == "ACM101" and p.roles == ["PM"] and p.health == "Caution" and p.late == 1
    assert [s.name for s in p.next] == ["Storyboards", "Look Dev"]          # soonest (overdue) first
    assert p.next[1].who == "Jordan"
    assert Work(tmp_path).board.projects[0].next[0].name == "Storyboards"     # cached for offline
