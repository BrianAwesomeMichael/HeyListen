"""Reading the saved meeting notes back: the list for the notes viewer, a short
summary of each, and "last time with these people" for the agenda."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

_cache: dict[Path, tuple[float, "NoteInfo"]] = {}


@dataclass
class NoteInfo:
    path: Path
    title: str = ""
    when: datetime | None = None
    client: str = ""          # the client folder it is in
    job: str = ""
    kind: str = ""
    people: list[str] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)    # bullets from ## Summary
    actions: list[str] = field(default_factory=list)    # bullets from ## Action items

    @property
    def label(self) -> str:
        return self.title or self.path.stem


def _skip(p: Path, root: Path) -> bool:
    rel = p.relative_to(root).parts[:-1]
    return any(part.startswith(("_", ".")) or part.endswith(" files") for part in rel)


def note_files(root: Path) -> list[Path]:
    if not root.exists():
        return []
    files = [p for p in root.rglob("*.md") if not _skip(p, root)]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)


def _section(text: str, name: str) -> list[str]:
    m = re.search(rf"(?ms)^##\s+{re.escape(name)}\s*$(.*?)(?=^##\s|\Z)", text)
    if not m:
        return []
    out = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if line.startswith(("- ", "* ")):
            item = re.sub(r"^[-*]\s+(\[[ xX]\]\s+)?", "", line).strip()
            if item and item.lower().rstrip(".") != "none":
                out.append(item)
    return out


def read_note(path: Path, root: Path | None = None) -> NoteInfo:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return NoteInfo(path)
    hit = _cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    info = NoteInfo(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return info
    m = re.search(r"(?m)^#\s+(.+)$", text)
    info.title = m.group(1).strip() if m else path.stem
    m = re.match(r"(\d{4}-\d{2}-\d{2})", path.stem)
    t = re.search(r"·\s*(\d{1,2}:\d{2})", text[:600])
    if m:
        try:
            info.when = datetime.strptime(m.group(1) + (" " + t.group(1) if t else ""),
                                          "%Y-%m-%d %H:%M" if t else "%Y-%m-%d")
        except ValueError:
            info.when = None
    if info.when is None:
        info.when = datetime.fromtimestamp(mtime)
    if root is not None:
        parts = path.relative_to(root).parts
        info.client = parts[0] if len(parts) > 1 else ""
    m = re.search(r"\*\*Job:\*\*\s*([^·\n]+)", text)
    info.job = m.group(1).strip() if m else ""
    m = re.search(r"\*\*Type:\*\*\s*([^·\n]+)", text)
    info.kind = m.group(1).strip() if m else ""
    people: list[str] = []
    for key in ("Attendees", "Us"):
        m = re.search(rf"\*\*{key}:\*\*\s*(.+)", text)
        if m:
            people += [re.sub(r"\s*\(.*?\)|<.*?>", "", p).strip() for p in m.group(1).split(",")]
    m = re.search(r"Speakers:\s*(.+)", text[:800])
    if m:
        people += [p.strip() for p in m.group(1).split(",")]
    info.people = list(dict.fromkeys(p for p in people if p and not re.match(r"Speaker \d+$", p)))
    info.summary = _section(text, "Summary")
    info.actions = _section(text, "Action items")
    _cache[path] = (mtime, info)
    return info


def all_notes(root: Path, limit: int = 300) -> list[NoteInfo]:
    notes = [read_note(p, root) for p in note_files(root)[:limit]]
    return sorted(notes, key=lambda n: n.when or datetime.min, reverse=True)


def related_notes(notes: list[NoteInfo], meeting, limit: int = 3, me: str = "") -> list[NoteInfo]:
    """Earlier meetings with the same people, client or job, newest first."""
    from .clickup import code_in

    if meeting is None:
        return []
    me_first = me.split()[0].lower() if me else ""
    names = {p.name.lower() for p in meeting.attendees if p.name} - ({me.lower()} if me else set())
    firsts = {n.split()[0] for n in names if n} - ({me_first} if me_first else set())
    client = (meeting.client or "").lower()
    code = code_in(meeting.title)
    scored = []
    for n in notes:
        if n.when is not None and n.when >= meeting.start:
            continue
        s = 0
        if client and client not in ("internal", "unsorted", "other") and n.client.lower() == client:
            s += 2
        ppl = {p.lower() for p in n.people}
        s += 3 * len(names & ppl)
        s += 1 * len(firsts & {p.split()[0] for p in ppl if p})
        if code and code in (code_in(n.job) or code_in(n.title)):
            s += 6
        if n.title.strip().lower() == meeting.title.strip().lower():
            s += 4                         # the same recurring meeting
        if s >= 3:
            scored.append((s, n))
    scored.sort(key=lambda x: (x[1].when or datetime.min), reverse=True)
    best = sorted(scored[:12], key=lambda x: -x[0])[:limit]
    return sorted((n for _, n in best), key=lambda n: n.when or datetime.min, reverse=True)
