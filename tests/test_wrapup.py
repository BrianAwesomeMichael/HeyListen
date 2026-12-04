from datetime import datetime, timedelta

from heylisten.core.coach import TLine
from heylisten.core.events import Caption
from heylisten.core.feedback import SuggestionFeedback
from heylisten.core.knowledge import Knowledge
from heylisten.core.meeting import meeting_type
from heylisten.core.notes import NotesWriter
from heylisten.core.redact import Redactor
from heylisten.core.wrapup import JobBook, TodoList, make_wrapup, parse_wrapup

CLAUDE_TEXT = """## Summary
- Abbott diabetes video is ready to send.
- Bumpers are not needed for the approval cut.

## Decisions
- Send the cut without bumpers.

## Action items
- [Me] Send the Abbott diabetes video to the client by Friday
- [Person A] Check the budget formatting
- [Team] Pick a date for the next shoot

## Job
Abbott diabetes video
"""


def test_parse_wrapup():
    w = parse_wrapup(CLAUDE_TEXT, {"me", "brian"})
    assert "## Summary" in w.summary and "## Decisions" in w.summary and "Action" not in w.summary
    assert [(t.owner, t.mine) for t in w.todos] == [("Me", True), ("Person A", False), ("Team", False)]
    assert w.job == "Abbott diabetes video"
    assert parse_wrapup("## Action items\n- None\n## Job\nUnknown", {"me"}).todos == []


def test_make_wrapup_restores_names():
    class FakeClaude:
        def available(self):
            return True, ""

        def complete(self, system, user, **kw):
            assert "Jordyn" not in user and "Me:" in user
            return "## Summary\n- ok\n## Action items\n- [Person A] Send the deck\n## Job\nUnknown"

    lines = [TLine(0, 2, "Jordyn Tate", "Brian can you send the deck", False), TLine(3, 5, "Brian", "Sure", True)]
    w = make_wrapup(lines, None, FakeClaude(), Redactor(), {"Jordyn Tate", "Jordyn"}, "Brian")
    assert w.todos[0].owner == "Jordyn"


def test_todos_and_jobs(tmp_path):
    todos = TodoList(tmp_path / "todos.json")
    w = parse_wrapup(CLAUDE_TEXT, {"me"})
    todos.add_many([t for t in w.todos if t.mine])
    again = TodoList(tmp_path / "todos.json")
    assert [t.text for t in again.open_mine()] == ["Send the Abbott diabetes video to the client by Friday"]
    again.set_done(again.items[0].id, True)
    assert TodoList(tmp_path / "todos.json").open_mine() == []
    jobs = JobBook(tmp_path / "jobs.json")
    jobs.use("Abbott diabetes video", "Abbott")
    jobs.use("Boston pump animation", "Boston")
    assert JobBook(tmp_path / "jobs.json").names("Boston")[0] == "Boston pump animation"


def test_meeting_types():
    assert meeting_type("Boston discovery call", "Boston") == "Discovery"
    assert meeting_type("Project Kick-off: Abbott", "Abbott") == "Kickoff"
    assert meeting_type("Daily Huddle", "Internal") == "Huddle"
    assert meeting_type("Pump animation", "Boston") == "Client meeting"
    assert meeting_type("Lunch", "Internal") == "Internal"
    assert meeting_type("Intro chat", "", {"Sales": ["intro"]}) == "Sales"


def test_reference_docs_by_kind(tmp_path):
    ref = tmp_path / "_Reference"
    for rel in ("all.md", "Discovery/questions.md", "Kickoff/plan.md", "Products/pump.md"):
        (ref / rel).parent.mkdir(parents=True, exist_ok=True)
        (ref / rel).write_text("text", encoding="utf-8")
    kinds = ["Discovery", "Kickoff", "Huddle"]
    names = lambda k: sorted(p.name for p in Knowledge([ref], k, kinds).files())  # noqa: E731
    assert names("Discovery") == ["all.md", "pump.md", "questions.md"]
    assert names("Huddle") == ["all.md", "pump.md"]


def test_notes_screenshots_off_record_and_move(tmp_path):
    start = datetime(2026, 12, 4, 9, 0, 0)
    w = NotesWriter(tmp_path / "Internal", "Huddle", start, delay_s=60)
    w(Caption(id=1, text="First line.", final=True, source="mic", start_s=1, end_s=2))
    w(Caption(id=2, text="Second line.", final=True, source="mic", start_s=30, end_s=31))
    shot = w.files_dir / "09-00-10.png"
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"png")
    w.add_screenshot(start + timedelta(seconds=10), shot)
    w.write()
    text = w.path.read_text(encoding="utf-8")
    assert text.index("## Screenshots") < text.index("![Screenshot 09:00:10]") < text.index("## Transcript")
    assert text.index("First line") < text.index("09:00:10 · screenshot taken") < text.index("Second line")
    w.move_to(tmp_path / "Abbott")
    assert w.path.parent.name == "Abbott" and (w.files_dir / "09-00-10.png").exists()
    assert not (tmp_path / "Internal" / "2026-12-04 Huddle.md").exists()
    w.set_off_record(True)
    assert not w.path.exists() and not w.files_dir.exists()
    w.write()
    assert not w.path.exists()


def test_feedback_prompt_block(tmp_path):
    fb = SuggestionFeedback(tmp_path / "fb.json")
    fb.add("Sure Jordyn, I'll send it.", "misheard")
    fb.add("Per our discussion, I shall endeavour to send it.", "style", better="Yep, sending it today.")
    block = SuggestionFeedback(tmp_path / "fb.json").prompt_block(lambda t: t)
    assert "endeavour" in block and "Yep, sending it today." in block
    assert "Jordyn" not in block          # "misheard" is the transcript's fault: not a lesson
