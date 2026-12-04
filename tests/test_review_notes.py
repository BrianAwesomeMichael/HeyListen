"""Your performance review is kept in the meeting's notes ("How I did")."""

from datetime import datetime

from heylisten.core.coach import Review, notes_section, set_notes_section
from heylisten.core.events import Caption
from heylisten.core.notes import NotesWriter
from heylisten.ui.notes_view import ordered, split_sections

R = Review(when="2026-12-04T11:56", title="Sync", score=5, headline="You fixed it but never set a next step.",
           goals=["Lead with the outcome."], stats=["You talked 62% of the time"],
           text="Score: 5/10 - You fixed it but never set a next step.\n\n## What hurt you\n- Blamed the setup.\n\n"
                "## Do this next meeting\n- Lead with the outcome.\n")


def test_section_keeps_its_headings_inside():
    md = notes_section(R)
    assert md.startswith("## How I did\n\n**5/10**: You fixed it")
    assert "#### What hurt you" in md and "\n## What hurt you" not in md
    assert "Score: 5/10" not in md and "You talked 62% of the time" in md
    assert "not counted" in notes_section(R, counted=False)


def test_live_notes_put_it_after_the_wrapup(tmp_path):
    w = NotesWriter(tmp_path, "Sync", datetime(2026, 12, 4, 11, 31), delay_s=60)
    w(Caption(id=1, text="Hello.", final=True, source="mic", start_s=1, end_s=2))
    w.extra_sections = ["## Summary\n- s\n\n## Action items\n- [ ] a"]
    w.review_md = notes_section(R)
    w.files_dir.mkdir(parents=True)
    shot = w.files_dir / "11-40-00.png"
    shot.write_bytes(b"png")
    w.add_screenshot(datetime(2026, 12, 4, 11, 40), shot)
    w.close()
    titles = [t for t, _ in split_sections(w.path.read_text(encoding="utf-8"))[1]]
    assert titles == ["Summary", "Action items", "Screenshots", "How I did", "Transcript"]
    from heylisten.ui.notes_view import FOLDED_BY_DEFAULT, note_markdown
    md = note_markdown(w.path, set(FOLDED_BY_DEFAULT))
    assert "▾ Summary" in md and "▾ Screenshots" in md
    assert "▸ How I did" in md and "▸ Transcript" in md and "What hurt you" not in md


def test_added_to_saved_notes_and_replaced(tmp_path):
    md = tmp_path / "n.md"
    md.write_text("# Sync\n\n## Summary\n- s\n\n## Transcript\n\nhi\n\n## Terms to know\n- **A**: b\n", encoding="utf-8")
    assert set_notes_section(md, notes_section(R))
    assert set_notes_section(md, notes_section(R, counted=False))       # again: replaced, not added twice
    text = md.read_text(encoding="utf-8")
    assert text.count("## How I did") == 1 and "not counted" in text
    assert [t for t, _ in split_sections(text)[1]] == ["Summary", "How I did", "Transcript", "Terms to know"]
    assert [t for t, _ in ordered(split_sections(text)[1])][1] == "How I did"
    set_notes_section(md, "")                                            # removed
    assert "How I did" not in md.read_text(encoding="utf-8")
