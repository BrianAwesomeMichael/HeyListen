"""Your work in ClickUp, for the home window: tasks assigned to you, and the
projects you lead (PM, Lead or CD/AD on the project) with where they're at:
health, and the next steps with their due dates ("Look Dev · due in 3 days").

Read-only. Cached in the data folder (clickup_work.json) so it shows offline."""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

from .clickup import ClickUpError, JobCatalog, friendly

log = logging.getLogger(__name__)

ROLE_RE = re.compile(r"(?<![A-Za-z])(PM|Lead|CD|AD)(?![A-Za-z])", re.I)


def role_of(field_name: str) -> str:
    """'05. PM' -> 'PM', 'CD/AD' -> 'CD/AD', '06. Lead' -> 'Lead'."""
    roles = [m.group(1).upper() if m.group(1).lower() != "lead" else "Lead" for m in ROLE_RE.finditer(field_name)]
    return "/".join(dict.fromkeys(roles))


def _day(ms) -> str:
    try:
        return datetime.fromtimestamp(int(ms) / 1000).date().isoformat() if ms else ""
    except (TypeError, ValueError, OSError):
        return ""


def due_in(due: str, today: date) -> str:
    """'due in 3 days', 'due today', '2 days late'."""
    if not due:
        return "no date"
    try:
        d = date.fromisoformat(due)
    except ValueError:
        return due
    n = (d - today).days
    if n < -1:
        return f"{-n} days late"
    if n == -1:
        return "1 day late"
    if n == 0:
        return "due today"
    if n == 1:
        return "due tomorrow"
    if n <= 14:
        return f"due in {n} days"
    return f"due {d:%d %b}".replace(" 0", " ")


@dataclass
class WorkItem:
    id: str
    name: str
    url: str = ""
    status: str = ""
    due: str = ""               # YYYY-MM-DD
    job: str = ""               # list name: "BSC279 - EP Office Video Walls - Phase 2"
    client: str = ""
    who: str = ""               # assignees' first names
    list_id: str = ""
    mine: bool = False          # assigned to you


@dataclass
class Project:
    code: str
    name: str
    client: str
    url: str
    roles: list[str] = field(default_factory=list)     # your roles: PM, Lead, CD/AD
    list_id: str = ""
    health: str = ""            # On Track | Caution | Critical | On Hold | Ready to Close
    next: list[WorkItem] = field(default_factory=list)  # open steps with due dates, soonest first
    late: int = 0


@dataclass
class WorkBoard:
    assigned: list[WorkItem] = field(default_factory=list)
    projects: list[Project] = field(default_factory=list)
    leads: list[WorkItem] = field(default_factory=list)   # sales leads you're on (not running jobs yet)
    synced: str = ""
    error: str = ""


def _item(t: dict, jobs_by_list: dict) -> WorkItem:
    lst = t.get("list") or {}
    job = jobs_by_list.get(str(lst.get("id", "")))
    who = ", ".join((a.get("username") or "").split()[0] for a in t.get("assignees", []) if a.get("username"))
    name = t.get("name", "")
    if job is not None and job.code:       # "BSC279: Look Dev" -> "Look Dev" (the job is shown separately)
        name = re.sub(rf"^\s*{re.escape(job.code)}\s*[:\-–]\s*", "", name)
    return WorkItem(str(t.get("id")), name, t.get("url", ""), (t.get("status") or {}).get("status", "")
                    if isinstance(t.get("status"), dict) else str(t.get("status", "")),
                    _day(t.get("due_date")), lst.get("name", ""), job.client if job else "", who,
                    str(lst.get("id", "")))


class WorkState:
    """How you like the My work tab: what's folded, when you last opened each job, and the
    tasks you've told it to ignore (late on paper, but not really). Kept in work_ui.json."""

    def __init__(self, path: Path):
        self.path = path
        self.folded: dict[str, bool] = {}
        self.seen: dict[str, str] = {}       # key -> when you last opened it
        self.ignored: dict[str, str] = {}    # ClickUp task id -> when
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.folded, self.seen, self.ignored = raw.get("folded", {}), raw.get("seen", {}), raw.get("ignored", {})
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("Could not read %s", path)

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"folded": self.folded, "seen": self.seen, "ignored": self.ignored},
                                            indent=1), encoding="utf-8")
        except OSError:
            log.exception("Could not save %s", self.path)

    def is_folded(self, key: str, default: bool = True) -> bool:
        return self.folded.get(key, default)

    def set_folded(self, key: str, folded: bool) -> None:
        self.folded[key] = folded
        self.seen[key] = datetime.now().isoformat(timespec="seconds")
        self.save()

    def recently_seen(self, key: str, hours: float = 24) -> bool:
        try:
            return (datetime.now() - datetime.fromisoformat(self.seen[key])).total_seconds() < hours * 3600
        except (KeyError, ValueError):
            return False

    def should_open(self, key: str, urgent: bool) -> bool:
        """Folded, but something is due within 3 days and you haven't looked at it lately: open it."""
        if not self.is_folded(key):
            return True
        return urgent and not self.recently_seen(key)

    def ignore(self, task_id: str, on: bool = True) -> None:
        if on:
            self.ignored[task_id] = datetime.now().isoformat(timespec="seconds")
        else:
            self.ignored.pop(task_id, None)
        self.save()


def urgent(due: str, today: date, days: int = 3) -> bool:
    """Due within the next few days (or already late)."""
    if not due:
        return False
    try:
        return (date.fromisoformat(due) - today).days < days
    except ValueError:
        return False


class Work:
    """Fetches and keeps your ClickUp work (see the module doc)."""

    def __init__(self, data_path: Path):
        self.path = data_path / "clickup_work.json"
        self.board = WorkBoard()
        self._lock = threading.Lock()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.board = WorkBoard(
                [WorkItem(**i) for i in raw.get("assigned", [])],
                [Project(**{**p, "next": [WorkItem(**n) for n in p.get("next", [])]}) for p in raw.get("projects", [])],
                [WorkItem(**i) for i in raw.get("leads", [])],
                raw.get("synced", ""))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            log.exception("Could not read %s", self.path)

    def due_for_sync(self, minutes: float = 15) -> bool:
        if not self.board.synced:
            return True
        try:
            return (datetime.now() - datetime.fromisoformat(self.board.synced)).total_seconds() > minutes * 60
        except ValueError:
            return True

    def sync(self, catalog: JobCatalog) -> str:
        """Blocking. Needs the job list (catalog) synced first."""
        try:
            c = catalog.client()
            uid = str(catalog.user.get("id") or c.user().get("id"))
            team = catalog.team_id
            if not team:
                raise ClickUpError("Sync the ClickUp jobs first.")
            jobs_by_list = {j.id: j for j in catalog.jobs}
            open_jobs = [j for j in catalog.jobs if not j.closed]

            assigned_raw = self._team_tasks(c, team, {"assignees[]": uid, "include_closed": "false",
                                                      "subtasks": "true", "order_by": "due_date"})
            assigned = [_item(t, jobs_by_list) for t in assigned_raw]
            for a in assigned:
                a.mine = True
            assigned.sort(key=lambda w: (w.due or "9999", w.name))
            leads: dict[str, WorkItem] = {}

            # Your roles: user fields named PM / Lead / CD/AD on the project's main task.
            fields = c.get(f"/list/{open_jobs[0].id}/field").get("fields", []) if open_jobs else []
            role_fields = [(f["id"], role_of(f.get("name", ""))) for f in fields
                           if f.get("type") == "users" and role_of(f.get("name", ""))]
            led: dict[str, Project] = {}
            for fid, role in role_fields:
                cf = json.dumps([{"field_id": fid, "operator": "ANY", "value": [int(uid)]}])
                for t in self._team_tasks(c, team, {"custom_fields": cf, "include_closed": "false",
                                                    "subtasks": "true"}):
                    job = jobs_by_list.get(str((t.get("list") or {}).get("id", "")))
                    if job is None:
                        if "lead" in ((t.get("list") or {}).get("name", "")).lower():   # the sales Leads list
                            leads.setdefault(str(t.get("id")), _item(t, jobs_by_list))
                        continue
                    if job.closed:
                        continue
                    p = led.setdefault(job.id, Project(job.code, job.name, job.client, job.url, list_id=job.id))
                    if role not in p.roles:
                        p.roles.append(role)
                    health = next((cfv.get("value", {}).get("name", "") for cfv in t.get("custom_fields", [])
                                   if cfv.get("name") == "Project Health" and isinstance(cfv.get("value"), dict)), "")
                    p.health = p.health or health
            today = date.today().isoformat()
            for list_id, p in led.items():
                tasks = c.get(f"/list/{list_id}/task", include_closed="false", subtasks="true").get("tasks", [])
                steps = [_item(t, jobs_by_list) for t in tasks if t.get("due_date")
                         and t.get("name", "").strip().lower() != p.name.lower()]   # not the project's own task
                steps.sort(key=lambda s: s.due)
                p.late = sum(1 for s in steps if s.due < today)
                p.next = steps[:12]
            projects = sorted(led.values(), key=lambda p: (p.next[0].due if p.next else "9999", p.code))
        except Exception as exc:
            msg = friendly(exc)
            if not isinstance(exc, (ClickUpError, urllib.error.URLError)):
                log.exception("ClickUp work sync failed")
            with self._lock:
                self.board.error = msg
            return msg
        with self._lock:
            self.board = WorkBoard(assigned, projects, sorted(leads.values(), key=lambda w: (w.due or "9999", w.name)),
                                   datetime.now().isoformat(timespec="seconds"))
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(asdict(self.board), indent=1, ensure_ascii=False), encoding="utf-8")
            except OSError:
                log.exception("Could not save %s", self.path)
        log.info("ClickUp work: %d assigned, %d projects you lead, %d leads", len(assigned), len(projects), len(leads))
        return f"{len(assigned)} tasks, {len(projects)} projects, {len(leads)} leads"

    @staticmethod
    def _team_tasks(c, team: str, params: dict) -> list[dict]:
        out, page = [], 0
        while page < 10:
            r = c.get(f"/team/{team}/task", page=page, **params)
            out += r.get("tasks", [])
            if r.get("last_page", True) or not r.get("tasks"):
                break
            page += 1
        return out
