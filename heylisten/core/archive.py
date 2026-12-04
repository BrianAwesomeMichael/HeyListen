"""Closed jobs: when a job is closed in ClickUp, its meeting notes are moved to
Meeting Notes/_Archive/<Client>/<Job>/ and its open to-dos are put away. Nothing
is deleted: you are told it's safe to delete the folder, keep it elsewhere, or
move it to the job that carries the work on.

Notes can also be moved to another job one at a time (filed under the wrong job).
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .clickup import Job, code_in
from .notelib import read_note

log = logging.getLogger(__name__)

ARCHIVE = "_Archive"


@dataclass
class ArchivedJob:
    code: str
    name: str
    client: str
    when: str               # when it was archived
    path: str               # the archive folder
    notes: int = 0          # meetings moved
    todos: int = 0          # open to-dos put away
    status: str = "new"     # new (tell the user) | seen | moved (transferred to another job)
    moved_to: str = ""


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    n = 2
    while True:
        cand = path.with_name(f"{path.stem} ({n}){path.suffix}") if path.suffix else path.with_name(f"{path.name} ({n})")
        if not cand.exists():
            return cand
        n += 1


def move_note(md: Path, dest_dir: Path) -> Path:
    """Move a notes file and its screenshots folder ("<name> files") into dest_dir."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = _unique(dest_dir / md.name)
    files = md.with_name(f"{md.stem} files")
    shutil.move(str(md), str(target))
    if files.is_dir():
        shutil.move(str(files), str(_unique(dest_dir / f"{target.stem} files")))
    return target


def retag(md: Path, job_name: str, previous: str = "") -> None:
    """Point a notes file at another job (its **Job:** line)."""
    try:
        text = md.read_text(encoding="utf-8")
    except OSError:
        return
    label = job_name + (f" (moved from {previous})" if previous and previous != job_name else "")
    if re.search(r"\*\*Job:\*\*[^·\n]*", text):
        new = re.sub(r"\*\*Job:\*\*[^·\n]*", lambda _: f"**Job:** {label} ", text, count=1)
    else:
        lines = text.split("\n")
        at = next((i for i, l in enumerate(lines) if l.startswith("_Saved automatically")), 1)
        lines[at + 1:at + 1] = ["", f"**Job:** {label}"]
        new = "\n".join(lines)
    try:
        md.write_text(new, encoding="utf-8")
    except OSError as exc:
        log.warning("Could not relabel %s: %s", md, exc)


def _merge_dir(src: Path, dest: Path) -> list[tuple[Path, Path]]:
    """Move everything in src into dest (dest may exist). Returns (old, new) for each notes file."""
    moved = []
    dest.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        if item.suffix.lower() == ".md":
            moved.append((item, move_note(item, dest)))
    for item in sorted(src.iterdir()):          # whatever is left (reference docs, odd files)
        shutil.move(str(item), str(_unique(dest / item.name)))
    try:
        src.rmdir()
    except OSError:
        pass
    return moved


class JobArchive:
    def __init__(self, data_path: Path, notes_root: Path):
        self.path = data_path / "archive.json"
        self.root = notes_root
        self.items: list[ArchivedJob] = []
        self._lock = threading.Lock()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [ArchivedJob(**{k: v for k, v in i.items() if k in ArchivedJob.__dataclass_fields__})
                          for i in raw.get("jobs", [])]
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            log.exception("Could not read %s", self.path)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"jobs": [asdict(i) for i in self.items]}, indent=1, ensure_ascii=False),
                                 encoding="utf-8")
        except OSError:
            log.exception("Could not save %s", self.path)

    def pending(self) -> list[ArchivedJob]:
        return [i for i in self.items if i.status == "new"]

    def seen(self, code: str) -> None:
        with self._lock:
            for i in self.items:
                if i.code == code and i.status == "new":
                    i.status = "seen"
            self._save()

    # ---- finding a job's notes ------------------------------------------------------------------
    def _job_dirs(self, code: str) -> list[Path]:
        out = []
        if not self.root.exists():
            return out
        for client in self.root.iterdir():
            if not client.is_dir() or client.name.startswith(("_", ".")):
                continue
            for d in client.iterdir():
                if d.is_dir() and code_in(d.name) == code and not d.name.endswith(" files"):
                    out.append(d)
        return out

    def _loose_notes(self, code: str, skip: list[Path]) -> list[Path]:
        """Notes tagged with this job but saved outside its folder (e.g. right in the client folder)."""
        from .notelib import note_files

        out = []
        for p in note_files(self.root):
            if any(s in p.parents for s in skip):
                continue
            info = read_note(p, self.root)
            if code_in(info.job) == code:
                out.append(p)
        return out

    # ---- closing ----------------------------------------------------------------------------------
    def archive_closed(self, jobs: list[Job], todos=None) -> list[ArchivedJob]:
        """Archive every closed job that still has notes or open to-dos here. Returns the new ones."""
        new = []
        for job in jobs:
            if not job.closed or not job.code:
                continue
            try:
                item = self._archive(job, todos)
            except OSError as exc:
                log.warning("Could not archive %s: %s", job.name, exc)
                continue
            if item is not None:
                new.append(item)
        return new

    def _archive(self, job: Job, todos) -> ArchivedJob | None:
        dirs = self._job_dirs(job.code)
        loose = self._loose_notes(job.code, dirs)
        open_todos = [t for t in (todos.items if todos else []) if not t.done and not t.archived
                      and code_in(t.job) == job.code]
        if not dirs and not loose and not open_todos:
            return None
        dest = self.root / ARCHIVE / (job.client or "Other") / job.folder
        moved: list[tuple[Path, Path]] = []
        for d in dirs:
            moved += _merge_dir(d, dest)
        for md in loose:
            moved.append((md, move_note(md, dest)))
        if todos is not None:
            paths = {str(a): str(b) for a, b in moved}
            for t in open_todos:
                todos.update(t.id, archived=True, notes=paths.get(t.notes, t.notes))
        with self._lock:
            prev = next((i for i in self.items if i.code == job.code), None)
            item = ArchivedJob(job.code, job.name, job.client, datetime.now().isoformat(timespec="minutes"),
                               str(dest), len(moved) + (prev.notes if prev else 0), len(open_todos))
            self.items = [i for i in self.items if i.code != job.code] + [item]
            self._save()
        log.info("Archived closed job %s: %d notes, %d open to-dos -> %s", job.name, len(moved), len(open_todos), dest)
        return item

    # ---- moving to another job -------------------------------------------------------------------------
    def job_folder(self, job: Job, client: str = "") -> Path:
        return self.root / (job.client or client or "Other") / job.folder

    def transfer(self, item: ArchivedJob, new_job: Job, todos=None) -> int:
        """Move an archived job's notes (and its put-away to-dos) to the job that carries on the work."""
        src = Path(item.path)
        dest = self.job_folder(new_job, item.client)
        moved = _merge_dir(src, dest) if src.is_dir() else []
        for _, md in moved:
            retag(md, new_job.name, previous=item.name)
        if todos is not None:
            paths = {str(a): str(b) for a, b in moved}
            for t in todos.items:
                if code_in(t.job) == item.code and t.archived:
                    todos.update(t.id, archived=False, job=new_job.name, job_id=new_job.id,
                                 client=new_job.client or t.client, notes=paths.get(t.notes, t.notes))
        with self._lock:
            item.status, item.moved_to = "moved", new_job.name
            self._save()
        log.info("Moved %d notes from %s to %s", len(moved), item.name, new_job.name)
        return len(moved)

    def move_note_to_job(self, md: Path, new_job: Job, todos=None, client: str = "") -> Path:
        """One meeting was filed under the wrong job."""
        previous = read_note(md, self.root).job
        target = move_note(md, self.job_folder(new_job, client))
        retag(target, new_job.name, previous=previous)
        if todos is not None:
            for t in todos.items:
                if t.notes == str(md):
                    todos.update(t.id, notes=str(target), job=new_job.name, job_id=new_job.id,
                                 client=new_job.client or t.client)
        return target
