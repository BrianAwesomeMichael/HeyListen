"""ClickUp: the job list (one ClickUp list per job, "ACM101 - Lobby Video Wall", inside
a client folder), and to-dos sent there as tasks.

Uses a personal API token (ClickUp > Settings > Apps), kept in the system
password store like the Claude key. Only job names and the tasks you send leave
this PC; transcripts never go to ClickUp.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

from . import credentials

log = logging.getLogger(__name__)

API = "https://api.clickup.com/api/v2"
CODE_RE = re.compile(r"^\s*([A-Z0-9]{2,4}\d{3})\s*[-–—:]\s*(.+?)\s*$")
GROUP_FOLDERS = {"active", "closed", "archive", "_archive", "archived"}


class ClickUpError(Exception):
    pass


@dataclass
class Job:
    id: str            # the ClickUp list id
    code: str          # ACM101
    title: str         # Lobby Video Wall
    client: str        # Acme Medical
    closed: bool = False
    url: str = ""

    @property
    def name(self) -> str:
        return f"{self.code} - {self.title}" if self.code else self.title

    @property
    def folder(self) -> str:
        """Notes subfolder for this job (inside the client's folder)."""
        return re.sub(r'[<>:"/\\|?*]', "-", self.name)[:90].strip(" .")


def friendly(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (401, 403):
            return "ClickUp didn't accept the token. Make a new one in ClickUp > Settings > Apps and connect again."
        if exc.code == 404:
            return "ClickUp couldn't find that (it may have been moved or deleted)."
        if exc.code == 429:
            return "ClickUp says too many requests. Try again in a minute."
        return f"ClickUp answered with an error ({exc.code})."
    if isinstance(exc, urllib.error.URLError):
        return "Couldn't reach ClickUp. Check your internet connection."
    if isinstance(exc, ClickUpError):
        return str(exc)
    return "Something went wrong talking to ClickUp (details in the log)."


class ClickUpClient:
    def __init__(self, token: str, timeout: float = 20.0):
        self.token = token.strip()
        self.timeout = timeout

    def _call(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        url = API + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": self.token, "Content-Type": "application/json", "User-Agent": "HeyListen"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            raw = r.read()
        return json.loads(raw) if raw else {}

    def get(self, path: str, **params) -> dict:
        return self._call("GET", path, params or None)

    def post(self, path: str, body: dict) -> dict:
        return self._call("POST", path, body=body)

    def put(self, path: str, body: dict) -> dict:
        return self._call("PUT", path, body=body)

    # ---- reading ----------------------------------------------------------------------
    def user(self) -> dict:
        return self.get("/user").get("user", {})

    def teams(self) -> list[dict]:
        return self.get("/team").get("teams", [])

    def jobs(self, team_id: str, space_name: str = "") -> list[Job]:
        spaces = self.get(f"/team/{team_id}/space", archived="false").get("spaces", [])
        wanted = [s for s in spaces if s.get("name", "").strip().lower() == space_name.strip().lower()] \
            if space_name else []
        out: list[Job] = []
        for space in wanted or spaces:
            folders = self.get(f"/space/{space['id']}/folder", archived="false").get("folders", [])
            by_id = {f["id"]: f for f in folders}

            def chain(f: dict) -> list[str]:
                names, seen = [], set()
                while f is not None and f["id"] not in seen:
                    seen.add(f["id"])
                    names.append(f.get("name", ""))
                    parent = f.get("parent_folder") or f.get("parent") or ""
                    f = by_id.get(str(parent.get("id") if isinstance(parent, dict) else parent))
                return names                     # this folder first, then its parents

            for f in folders:
                names = chain(f)
                client = next((n for n in names if n.strip().lower() not in GROUP_FOLDERS), "")
                closed = any(n.strip().lower() in ("closed", "archive", "_archive", "archived") for n in names)
                for lst in f.get("lists", []) or []:
                    out.append(self._job(team_id, lst, client, closed))
            for lst in self.get(f"/space/{space['id']}/list", archived="false").get("lists", []):
                out.append(self._job(team_id, lst, "", False))
        by_code: dict[str, Job] = {}
        jobs = [j for j in out if j.code]       # only real jobs ("ABC123 - ..."), not "_General Tasks"
        for j in jobs:
            prev = by_code.get(j.code)
            if prev is None or (prev.closed and not j.closed):
                by_code[j.code] = j
        return sorted(by_code.values(), key=lambda j: (j.closed, j.client.lower(), j.code))

    @staticmethod
    def _job(team_id: str, lst: dict, client: str, closed: bool) -> Job:
        name = lst.get("name", "").strip()
        m = CODE_RE.match(name)
        code, title = (m.group(1), m.group(2)) if m else ("", name)
        return Job(str(lst["id"]), code, title, client, closed, f"https://app.clickup.com/{team_id}/v/li/{lst['id']}")

    def members(self, team_id: str) -> list[dict]:
        for t in self.teams():
            if str(t.get("id")) == str(team_id):
                return [m.get("user", {}) for m in t.get("members", [])]
        return []

    # ---- writing ------------------------------------------------------------------------
    def list_tasks(self, list_id: str) -> list[dict]:
        """Open tasks in a list, subtasks included (each has "parent": its parent's id or None)."""
        out, page = [], 0
        while page < 20:
            r = self.get(f"/list/{list_id}/task", subtasks="true", page=page)
            out += r.get("tasks", [])
            if r.get("last_page", True) or not r.get("tasks"):
                break
            page += 1
        return out

    def create_task(self, list_id: str, name: str, description: str = "", due: str = "",
                    assignees: list[int] | None = None, parent: str = "") -> dict:
        body: dict = {"name": name[:250], "description": description}
        if parent:
            body["parent"] = parent
        if due:
            d = datetime.strptime(due, "%Y-%m-%d").replace(hour=17)
            body["due_date"] = int(d.timestamp() * 1000)
            body["due_date_time"] = False
        if assignees:
            body["assignees"] = assignees
        return self.post(f"/list/{list_id}/task", body)

    def delete_task(self, task_id: str) -> None:
        self._call("DELETE", f"/task/{task_id}")

    def set_status_done(self, task_id: str) -> None:
        self.put(f"/task/{task_id}", {"status": "complete"})


def check_token(token: str) -> tuple[bool, str]:
    try:
        u = ClickUpClient(token, timeout=15).user()
        return True, f"Connected to ClickUp as {u.get('username') or u.get('email') or 'you'}."
    except Exception as exc:
        log.info("ClickUp token check failed: %s", exc)
        return False, friendly(exc)


def code_in(text: str) -> str:
    """'acm101', 'ACM 101', 'ACM-101' in a title -> 'ACM101'."""
    m = re.search(r"\b([A-Za-z]{2,3}\d?)[\s\-_]?(\d{3})\b", text or "")
    return (m.group(1) + m.group(2)).upper() if m else ""


class JobCatalog:
    """The jobs from ClickUp, cached in the data folder so the app works offline."""

    def __init__(self, cfg, data_path: Path):
        self.cfg = cfg                      # ClickUpConfig
        self.path = data_path / "clickup_jobs.json"
        self.jobs: list[Job] = []
        self.team_id = ""
        self.user: dict = {}
        self.synced = ""
        self.error = ""
        self._lock = threading.Lock()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.jobs = [Job(**j) for j in raw.get("jobs", [])]
            self.team_id, self.user, self.synced = raw.get("team_id", ""), raw.get("user", {}), raw.get("synced", "")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            log.exception("Could not read %s", self.path)

    # ---- connection ---------------------------------------------------------------------
    @staticmethod
    def token() -> str:
        return credentials.get_secret(credentials.CLICKUP)

    @property
    def connected(self) -> bool:
        return self.cfg.enabled and bool(self.token())

    def client(self) -> ClickUpClient:
        tok = self.token()
        if not tok:
            raise ClickUpError("ClickUp isn't connected. Settings > Connect ClickUp.")
        return ClickUpClient(tok)

    def due_for_sync(self) -> bool:
        if not self.connected:
            return False
        if not self.synced:
            return True
        try:
            age = time.time() - datetime.fromisoformat(self.synced).timestamp()
        except ValueError:
            return True
        return age > max(5.0, self.cfg.sync_minutes) * 60

    def sync(self) -> str:
        """Blocking: fetch the job list. Returns a short status line."""
        try:
            c = self.client()
            user = c.user()
            team = self.cfg.workspace_id or self.team_id
            if not team:
                teams = c.teams()
                if not teams:
                    raise ClickUpError("That ClickUp account has no workspace.")
                team = str(teams[0]["id"])
            jobs = c.jobs(team, self.cfg.space)
        except Exception as exc:
            self.error = friendly(exc)
            if not isinstance(exc, (ClickUpError, urllib.error.URLError)):
                log.exception("ClickUp sync failed")
            return self.error
        with self._lock:
            self.jobs, self.team_id, self.error = jobs, team, ""
            self.user = {k: user.get(k) for k in ("id", "username", "email")}
            self.synced = datetime.now().isoformat(timespec="seconds")
            self._save()
        open_jobs = sum(1 for j in jobs if not j.closed)
        log.info("ClickUp: %d jobs (%d open)", len(jobs), open_jobs)
        return f"{open_jobs} open jobs from ClickUp"

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"synced": self.synced, "team_id": self.team_id, "user": self.user,
                                       "jobs": [asdict(j) for j in self.jobs]}, indent=1, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            log.exception("Could not save %s", self.path)

    # ---- finding jobs ---------------------------------------------------------------------
    def clients(self) -> list[str]:
        return list(dict.fromkeys(j.client for j in self.jobs if j.client and not j.closed))

    def find(self, text: str) -> Job | None:
        """The job named by this text: its full name, or a job code in it."""
        t = (text or "").strip().lower()
        if not t:
            return None
        for j in self.jobs:
            if j.name.lower() == t or j.title.lower() == t:
                return j
        code = code_in(text)
        return next((j for j in self.jobs if j.code == code), None) if code else None

    def client_of(self, text: str) -> str:
        """Client from a job code, even for a code that isn't in ClickUp (ACM... -> that client)."""
        job = self.find(text)
        if job is not None:
            return job.client
        code = code_in(text)
        prefix = re.match(r"[A-Z]+", code).group(0) if code else ""
        if prefix:
            hits = [j.client for j in self.jobs if j.code.startswith(prefix) and j.client]
            if hits:
                return max(set(hits), key=hits.count)
        return ""

    def for_client(self, client: str, include_closed: bool = False) -> list[Job]:
        c = (client or "").lower()
        jobs = [j for j in self.jobs if include_closed or not j.closed]
        return sorted(jobs, key=lambda j: (j.client.lower() != c, j.closed, j.client.lower(), j.code))

    def guess(self, title: str, client: str = "", text: str = "") -> Job | None:
        """Best job for a meeting: a code in the title or the wrap-up's job line, else word overlap
        with the job names of this client."""
        for s in (title, text):
            j = self.find(s)
            if j is not None:
                return j
        words = {w for w in re.findall(r"[a-z0-9]{3,}", f"{title} {text}".lower())} - {
            "meeting", "call", "sync", "weekly", "review", "with", "and", "the", "for", "animation", "video",
            "phase", "content", "updates", "library"}
        named = {(client or "").lower()} - {""}
        for c in self.clients():                  # a client's name says nothing about which of its jobs...
            cw = set(re.findall(r"[a-z0-9]{3,}", c.lower()))
            if cw and cw <= words:
                named.add(c.lower())              # ...but "Abbott diabetes video" does point at Abbott
            words -= cw
        best, score = None, 0.0
        for j in self.for_client(client):
            s = float(len(words & set(re.findall(r"[a-z0-9]{3,}", j.title.lower()))))
            if j.client.lower() in named:
                s += 0.5
            if s > score:
                best, score = j, s
        return best if score >= 1.5 else None     # two words of the job's name, or one plus the same client


def list_id(text: str) -> str:
    """A ClickUp list from its id or a link to it (…/v/li/901234567 or …/li/901234567)."""
    t = (text or "").strip()
    m = re.search(r"/(?:v/)?li/(\d+)", t) or re.fullmatch(r"(\d{6,})", t)
    return m.group(1) if m else ""


def personal_parent(c: ClickUpClient, list_id: str, client: str, job: "Job | None",
                    cache: dict | None = None) -> str:
    """In your personal list, the task to put a to-do under: client ▸ job, made if missing.
    Your own tasks are reused: a job task matches by its code (INS002 - Embrace Updates is INS002)."""
    cache = cache if cache is not None else {}
    if "tasks" not in cache:
        cache["tasks"] = c.list_tasks(list_id)
    tasks = cache["tasks"]
    parent = ""
    if client:
        top = next((t for t in tasks if not t.get("parent") and t.get("name", "").strip().lower() == client.lower()), None)
        if top is None:
            top = c.create_task(list_id, client, "Added by HeyListen.")
            top.setdefault("parent", None)
            top.setdefault("name", client)
            tasks.append(top)
        parent = str(top["id"])
    if job is not None:
        def same_job(t):
            n = t.get("name", "")
            return (job.code and code_in(n) == job.code) or n.strip().lower() == job.name.lower()
        under = [t for t in tasks if str(t.get("parent") or "") == parent] if parent else \
            [t for t in tasks if not t.get("parent")]
        jt = next((t for t in under if same_job(t)), None)
        if jt is None:
            jt = c.create_task(list_id, job.name, f"Job: {job.url}\nAdded by HeyListen." if job.url else
                               "Added by HeyListen.", parent=parent)
            jt["parent"] = parent or None
            jt.setdefault("name", job.name)
            tasks.append(jt)
        parent = str(jt["id"])
    return parent


def send_todo(catalog: JobCatalog, todo, cache: dict | None = None) -> tuple[bool, str, str, str]:
    """Create a ClickUp task for a to-do. Yours go to your personal list, under client ▸ job
    (subtasks); someone else's go to the job's list. Blocking.
    Returns (ok, message, task id, task url)."""
    job = None
    if todo.job_id:
        job = next((j for j in catalog.jobs if j.id == todo.job_id), None) or Job(todo.job_id, "", todo.job, "")
    job = job or catalog.find(todo.job)
    personal = list_id(getattr(catalog.cfg, "my_list", "")) if todo.mine else ""
    if todo.mine and not personal:
        return False, "Set your personal ClickUp list first (Settings > ClickUp).", "", ""
    if not personal and job is None:
        return False, "Pick a ClickUp job for this to-do first.", "", ""
    try:
        c = catalog.client()
        assignees = []
        if todo.mine and catalog.user.get("id"):
            assignees = [int(catalog.user["id"])]
        elif todo.owner and catalog.team_id:
            first = todo.owner.split()[0].lower()
            hits = [m for m in c.members(catalog.team_id)
                    if (m.get("username") or "").lower().split()[:1] == [first]
                    or (m.get("email") or "").lower().startswith(first + ".")]
            if len(hits) == 1:
                assignees = [int(hits[0]["id"])]
        desc = f"From the meeting \"{todo.meeting}\"" + (f" on {todo.created[:10]}" if todo.created else "") + \
            ("." if not todo.due_said else ". Deadline said in the meeting.")
        if job is not None:
            desc += f"\nJob: {job.name}" + (f" ({job.url})" if job.url else "")
        desc += "\nAdded by HeyListen."
        parent = ""
        if personal:     # your list, organised like the projects: client ▸ job ▸ to-do
            client = (job.client if job is not None and job.client else todo.client) or ""
            if client in ("Internal", "Unsorted", "Other"):
                client = ""
            parent = personal_parent(c, personal, client, job, cache)
        task = c.create_task(personal or job.id, todo.text, desc, todo.due, assignees, parent=parent)
    except Exception as exc:
        if not isinstance(exc, (ClickUpError, urllib.error.URLError)):
            log.exception("Could not create ClickUp task")
        return False, friendly(exc), "", ""
    where = "your personal list" if personal else job.name
    return True, f"Added to ClickUp: {where}", str(task.get("id", "")), task.get("url", "")


def due_group(due: str, today: date) -> str:
    if not due:
        return "No date"
    try:
        d = date.fromisoformat(due)
    except ValueError:
        return "No date"
    delta = (d - today).days
    if delta < 0:
        return "Overdue"
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Tomorrow"
    if delta < 7:
        return "This week"
    return "Later"


def due_text(due: str, today: date) -> str:
    if not due:
        return "no date"
    try:
        d = date.fromisoformat(due)
    except ValueError:
        return due
    delta = (d - today).days
    if delta < -1:
        return f"{-delta} days late"
    if delta == -1:
        return "due yesterday"
    if delta == 0:
        return "due today"
    if delta == 1:
        return "due tomorrow"
    if delta < 7:
        return f"due {d:%a}"
    return f"due {d:%d %b}".replace(" 0", " ")


def working_days_after(start: date, days: int, skip_weekends: bool = True) -> date:
    from datetime import timedelta

    d = start
    left = max(0, days)
    while left > 0:
        d += timedelta(days=1)
        if not skip_weekends or d.weekday() < 5:
            left -= 1
    if skip_weekends:
        while d.weekday() >= 5:
            d += timedelta(days=1)
    return d
