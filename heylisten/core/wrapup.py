"""After the meeting: summary, decisions, action items (to-dos), and the job it
belongs to. To-dos and job names are kept in the private data folder; the
summary and to-dos are also added to the meeting's notes file.
"""

from __future__ import annotations

import itertools
import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .coach import TLine, redact_transcript
from .redact import Redactor

log = logging.getLogger(__name__)

SYSTEM = """You write the wrap-up of a work meeting. Where the user works: {about}.
The meeting was on {today}.
The transcript is machine speech recognition and has errors and repeated words; read through them. "Me" is \
the user; Person A, Person B, Speaker N are others; [NAME], [DATE], [ID] are removed details.

Answer in Markdown, exactly in this shape:

## Summary
- 3 to 6 short bullets: what the meeting was about and where things landed.

## Decisions
- One bullet per decision actually made, or "- None".

## Action items
- [Owner] what they will do (due: YYYY-MM-DD)

Owner is Me, a Person letter, Speaker N, or Team. Only real commitments or requests (someone said they will \
do it, or was asked and agreed). Include what Me committed to even if said casually ("I'll send that"). \
Add "(due: YYYY-MM-DD)" only when a deadline was said ("by Friday", "end of next week", "tomorrow"): \
turn it into a date from the meeting date. No deadline said: leave it off. If there are none, write "- None".

## Job
One line: the project or job this meeting was mostly about, using the name people used (for example \
"Abbott diabetes video"), or "Unknown"."""


@dataclass
class Todo:
    id: int
    text: str
    owner: str = ""
    mine: bool = False
    done: bool = False
    meeting: str = ""
    client: str = ""
    job: str = ""
    created: str = ""
    due: str = ""             # YYYY-MM-DD
    due_said: bool = False    # the deadline was said in the meeting (not the default turnaround)
    job_id: str = ""          # ClickUp list id of the job
    clickup_id: str = ""      # the ClickUp task, once sent
    clickup_url: str = ""
    notes: str = ""           # path of the meeting's notes file
    archived: bool = False    # its job was closed in ClickUp: put away, not shown


DUE_RE = re.compile(r"\s*\((?:due|by)[:\s]*(\d{4}-\d{2}-\d{2})\)\s*\.?\s*$", re.I)


def split_due(task: str) -> tuple[str, str]:
    m = DUE_RE.search(task)
    return (task[:m.start()].rstrip(" .") + ("." if task[:m.start()].rstrip().endswith(".") else ""), m.group(1)) \
        if m else (task, "")


@dataclass
class WrapUp:
    summary: str = ""          # Markdown: Summary + Decisions
    todos: list[Todo] = field(default_factory=list)
    job: str = ""
    error: str = ""


def parse_wrapup(text: str, me_names: set[str]) -> WrapUp:
    w = WrapUp()
    parts = re.split(r"(?m)^##\s+", text)
    sections = {p.split("\n", 1)[0].strip().lower(): (p.split("\n", 1)[1] if "\n" in p else "") for p in parts if p}
    keep = []
    for name in ("summary", "decisions"):
        if name in sections:
            keep.append(f"## {name.title()}\n{sections[name].strip()}")
    w.summary = "\n\n".join(keep)
    ids = itertools.count(1)
    for line in sections.get("action items", "").splitlines():
        m = re.match(r"^\s*[-*]\s*\[([^\]]+)\]\s*(.+)$", line)
        if not m:
            continue
        owner, task = m.group(1).strip(), m.group(2).strip()
        if task.lower().rstrip(".") == "none":
            continue
        mine = owner.lower() == "me" or owner.split()[0].lower() in me_names
        task, due = split_due(task)
        w.todos.append(Todo(next(ids), task, "Me" if mine else owner, mine, due=due, due_said=bool(due)))
    job = sections.get("job", "").strip().splitlines()
    w.job = job[0].strip(" -*.\"") if job and job[0].strip().lower().rstrip(".") != "unknown" else ""
    return w


def make_wrapup(lines: list[TLine], meeting, claude, redactor: Redactor, names: set[str], me: str,
                about: str = "", when=None, guidance: str = "") -> WrapUp:
    """Blocking. Without Claude, returns an empty wrap-up with the reason in .error."""
    ok, why = claude.available() if claude else (False, "No Claude client")
    if not ok:
        return WrapUp(error=why)
    transcript, restore = redact_transcript(lines, redactor, names, me)
    head = []
    if meeting is not None:
        head.append(f"Meeting: {redactor.redact(meeting.title, names, me=me).text}")
        if meeting.agenda:
            head.append("Agenda:\n" + "\n".join(f"- {redactor.redact(a, names, me=me).text}" for a in meeting.agenda))
    prompt = "\n\n".join(head + [f"Transcript:\n{transcript}"] + ([guidance] if guidance else [])
                         + ["Write the wrap-up."])
    from .terms import DEFAULT_ABOUT
    try:
        from datetime import datetime
        when = when or datetime.now()
        system = SYSTEM.format(about=about or DEFAULT_ABOUT, today=f"{when:%A %Y-%m-%d}")
        text = restore.restore(claude.complete(system, prompt,
                                               max_tokens=6000, effort="low", timeout=150))
    except Exception as exc:
        from .errors import report
        return WrapUp(error=report(log, exc, context="Meeting wrap-up"))
    me_names = {"me"} | ({me.split()[0].lower()} if me else set())
    return parse_wrapup(text, me_names)


def wrapup_markdown(w: WrapUp, todos: list[Todo]) -> str:
    out = []
    if w.summary:
        out.append(w.summary.strip())
    if todos:
        items = [f"- [{'x' if t.done else ' '}] {t.text}" + (f" _({t.owner})_" if t.owner and not t.mine else "")
                 + (f" · due {t.due}" if t.due else "") for t in todos]
        out.append("## Action items\n" + "\n".join(items))
    return "\n\n".join(out)


class TodoList:
    """Your to-dos from meetings (todos.json in the data folder). The home window shows the open ones."""

    def __init__(self, path: Path):
        self.path = path
        self.items: list[Todo] = []
        self._lock = threading.Lock()
        try:
            raw = json.loads(path.read_text(encoding="utf-8")).get("items", [])
            self.items = [Todo(**{k: v for k, v in t.items() if k in Todo.__dataclass_fields__}) for t in raw]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            log.exception("Could not read %s", path)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"items": [asdict(t) for t in self.items]}, indent=1, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            log.exception("Could not save %s", self.path)

    def add_many(self, todos: list[Todo]) -> None:
        with self._lock:
            next_id = max((t.id for t in self.items), default=0) + 1
            for t in todos:
                t.id = next_id
                t.created = t.created or time.strftime("%Y-%m-%d %H:%M")
                next_id += 1
                self.items.append(t)
            self._save()

    def set_done(self, todo_id: int, done: bool) -> None:
        self.update(todo_id, done=done)

    def get(self, todo_id: int) -> Todo | None:
        return next((t for t in self.items if t.id == todo_id), None)

    def update(self, todo_id: int, **changes) -> None:
        with self._lock:
            for t in self.items:
                if t.id == todo_id:
                    for k, v in changes.items():
                        setattr(t, k, v)
            self._save()

    def remove(self, todo_id: int) -> None:
        with self._lock:
            self.items = [t for t in self.items if t.id != todo_id]
            self._save()

    def open_mine(self) -> list[Todo]:
        return sorted((t for t in self.items if t.mine and not t.done and not t.archived),
                      key=lambda t: (t.due or "9999", t.id))

    def owners(self) -> list[str]:
        """Other people with to-dos (what you're waiting on)."""
        return list(dict.fromkeys(t.owner for t in self.items if not t.mine and t.owner and not t.archived))

    def for_meeting(self, notes: str) -> list[Todo]:
        return [t for t in self.items if notes and t.notes == notes]


class JobBook:
    """Job / project names you have used, per client, to offer next time (jobs.json).
    Later this list comes from ClickUp."""

    def __init__(self, path: Path):
        self.path = path
        self.jobs: list[dict] = []
        try:
            self.jobs = json.loads(path.read_text(encoding="utf-8")).get("jobs", [])
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("Could not read %s", path)

    def names(self, client: str = "") -> list[str]:
        ordered = sorted(self.jobs, key=lambda j: (j.get("client") != client, -j.get("used", 0)))
        return list(dict.fromkeys(j["name"] for j in ordered if j.get("name")))

    def use(self, name: str, client: str) -> None:
        if not name:
            return
        for j in self.jobs:
            if j["name"].lower() == name.lower():
                j["used"] = j.get("used", 0) + 1
                j["client"] = client or j.get("client", "")
                break
        else:
            self.jobs.append({"name": name, "client": client, "used": 1})
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"jobs": self.jobs}, indent=1, ensure_ascii=False), encoding="utf-8")
        except OSError:
            log.exception("Could not save %s", self.path)
