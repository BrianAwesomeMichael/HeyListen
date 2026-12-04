"""Screenshots taken during a meeting are copied into its notes; the notes viewer's sections."""

import os
import struct
from datetime import datetime, timedelta

from heylisten.core.events import Caption, Term
from heylisten.core.notes import NotesWriter
from heylisten.core.screenshots import find_shots, import_shots
from heylisten.ui.notes_view import note_markdown, ordered, split_sections

START = datetime(2026, 12, 4, 11, 31, 0)


def png(path, w=800, h=600, when=None):
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"rest")
    if when is not None:
        os.utime(path, (when.timestamp(), when.timestamp()))
    return path


def test_only_shots_from_the_meeting_are_copied(tmp_path):
    shots = tmp_path / "Screenshots"
    shots.mkdir()
    png(shots / "before.png", when=START - timedelta(minutes=10))
    png(shots / "during.png", when=START + timedelta(minutes=5))
    (shots / "clip.mp4").write_bytes(b"video")
    os.utime(shots / "clip.mp4", ((START + timedelta(minutes=9)).timestamp(),) * 2)
    png(shots / "after.png", when=START + timedelta(hours=1))
    (shots / "notes.txt").write_text("x")
    end = START + timedelta(minutes=25)
    assert [p.name for _, p in find_shots([shots], START, end)] == ["during.png", "clip.mp4"]

    w = NotesWriter(tmp_path / "Notes", "Sync", START, delay_s=60)
    w(Caption(id=1, text="Hello.", final=True, source="mic", start_s=1, end_s=2))
    # Already saved by HeyListen from the clipboard (the same Win+Shift+S): not copied twice.
    w.files_dir.mkdir(parents=True)
    w.add_screenshot(START + timedelta(minutes=5, seconds=2), png(w.files_dir / "11-36-02.png"))
    assert import_shots(w, START, end, [shots]) == 1
    assert (w.files_dir / "11-40-00 clip.mp4").exists()
    w.close()
    text = w.path.read_text(encoding="utf-8")
    assert "▶ Screen recording" in text and "11-40-00 clip.mp4" in text
    assert import_shots(w, START, end, [shots]) == 0          # running again copies nothing new


def test_viewer_puts_terms_last_and_folds_them(tmp_path):
    w = NotesWriter(tmp_path, "Sync", START, delay_s=60)
    w(Caption(id=1, text="We need the PO.", final=True, source="mic", start_s=1, end_s=2))
    w(Term(term="PO", key="po", definition="Purchase order", source="glossary", known=False, status="found"))
    w.extra_sections = ["## Summary\n- Talked about the PO."]
    w.close()
    text = w.path.read_text(encoding="utf-8")
    titles = [t for t, _ in split_sections(text)[1]]
    assert titles == ["Summary", "Transcript", "Terms to know"]
    old = "# Old\n\n## Terms to know\n- **A**: b\n\n## Transcript\nx\n\n## Summary\n- s\n\n## Action items\n- [ ] a\n"
    assert [t for t, _ in ordered(split_sections(old)[1])] == ["Summary", "Action items", "Transcript", "Terms to know"]
    md = note_markdown(w.path, {"Terms to know"})
    assert "Purchase order" not in md and "▸ Terms to know" in md and "▾ Transcript" in md
    assert "Purchase order" in note_markdown(w.path, set())
