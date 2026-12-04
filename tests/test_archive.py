"""Closed jobs: notes archived (never deleted), moved to a new job, or one note moved."""

from heylisten.core.archive import JobArchive
from heylisten.core.clickup import Job
from heylisten.core.notelib import all_notes
from heylisten.core.wrapup import Todo, TodoList

NOTE = """# {title}

Friday 04 December 2026 · 11:31–11:56

_Saved automatically by HeyListen. Machine transcript: check before relying on it._

**Type:** Client meeting · **Job:** {job}

## Summary
- Talked about the renders.
"""

OLD = Job("1", "ACM099", "Catheter Illustrations", "Acme Medical", closed=True)
NEW = Job("2", "ACM105", "Catheter Illustrations Phase 3", "Acme Medical")
OPEN = Job("3", "ACM101", "Lobby Video Wall", "Acme Medical")


def setup(tmp_path):
    root = tmp_path / "Meeting Notes"
    job_dir = root / "Acme Medical" / OLD.folder
    (job_dir / "2026-12-01 Kickoff files").mkdir(parents=True)
    (job_dir / "2026-12-01 Kickoff.md").write_text(NOTE.format(title="Kickoff", job=OLD.name), encoding="utf-8")
    (job_dir / "2026-12-01 Kickoff files" / "11-40-00 shot.png").write_bytes(b"png")
    (job_dir / "brief.pdf").write_bytes(b"pdf")
    # A meeting tagged with the job but saved in the client folder itself.
    (root / "Acme Medical" / "2026-12-03 Review.md").write_text(NOTE.format(title="Review", job="ACM099 review"),
                                                               encoding="utf-8")
    other = root / "Acme Medical" / OPEN.folder
    other.mkdir()
    (other / "2026-12-02 Wall.md").write_text(NOTE.format(title="Wall", job=OPEN.name), encoding="utf-8")
    todos = TodoList(tmp_path / "data" / "todos.json")
    todos.add_many([Todo(0, "Send the sketches", "Me", True, job=OLD.name, due="2026-12-07",
                         notes=str(job_dir / "2026-12-01 Kickoff.md")),
                    Todo(0, "Done already", "Me", True, job=OLD.name, done=True),
                    Todo(0, "Wall renders", "Me", True, job=OPEN.name)])
    return root, todos, JobArchive(tmp_path / "data", root)


def test_closed_job_is_archived_not_deleted(tmp_path):
    root, todos, arch = setup(tmp_path)
    new = arch.archive_closed([OLD, OPEN], todos)
    assert len(new) == 1 and new[0].notes == 2 and new[0].todos == 1
    dest = root / "_Archive" / "Acme Medical" / OLD.folder
    assert (dest / "2026-12-01 Kickoff.md").exists() and (dest / "2026-12-03 Review.md").exists()
    assert (dest / "2026-12-01 Kickoff files" / "11-40-00 shot.png").exists() and (dest / "brief.pdf").exists()
    assert not (root / "Acme Medical" / OLD.folder).exists()
    assert (root / "Acme Medical" / OPEN.folder / "2026-12-02 Wall.md").exists()       # open job untouched
    assert [t.text for t in todos.open_mine()] == ["Wall renders"]                    # put away, not deleted
    assert [n.title for n in all_notes(root)] == ["Wall"]                               # archive is out of the list
    assert arch.pending()[0].code == "ACM099"
    assert arch.archive_closed([OLD], todos) == []                                      # nothing left to do
    arch.seen("ACM099")
    assert JobArchive(tmp_path / "data", root).pending() == []


def test_transfer_to_the_new_job(tmp_path):
    root, todos, arch = setup(tmp_path)
    item = arch.archive_closed([OLD], todos)[0]
    assert arch.transfer(item, NEW, todos) == 2
    dest = root / "Acme Medical" / NEW.folder
    text = (dest / "2026-12-01 Kickoff.md").read_text(encoding="utf-8")
    assert f"**Job:** {NEW.name} (moved from {OLD.name})" in text
    assert (dest / "2026-12-01 Kickoff files" / "11-40-00 shot.png").exists()
    t = next(t for t in todos.items if t.text == "Send the sketches")
    assert not t.archived and t.job == NEW.name and t.job_id == "2" and t.notes == str(dest / "2026-12-01 Kickoff.md")
    assert arch.pending() == [] and arch.items[0].moved_to == NEW.name


def test_move_one_note_to_another_job(tmp_path):
    root, todos, arch = setup(tmp_path)
    md = root / "Acme Medical" / OLD.folder / "2026-12-01 Kickoff.md"
    target = arch.move_note_to_job(md, OPEN, todos)
    assert target.parent == root / "Acme Medical" / OPEN.folder and not md.exists()
    assert (target.parent / "2026-12-01 Kickoff files").exists()
    assert OPEN.name in target.read_text(encoding="utf-8")
    assert next(t for t in todos.items if t.text == "Send the sketches").notes == str(target)
